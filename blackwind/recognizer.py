"""Visual element recognition using OpenCV template matching and RapidOCR."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from blackwind.config import RuleConfig


@dataclass
class MatchResult:
    """A recognized element in window client coordinates."""

    rule_name: str
    x: int
    y: int
    width: int
    height: int
    center_x: int
    center_y: int
    confidence: float
    matched_text: str | None = None

    def overlaps(self, other: MatchResult) -> bool:
        """Return True if this bounding box overlaps another bounding box."""
        return not (
            self.x + self.width <= other.x
            or other.x + other.width <= self.x
            or self.y + self.height <= other.y
            or other.y + other.height <= self.y
        )

    def contains_point(self, px: int, py: int) -> bool:
        """Return True if (px, py) lies inside this bounding box."""
        return self.x <= px <= self.x + self.width and self.y <= py <= self.y + self.height


class ElementRecognizer:
    """Recognizes UI elements in a captured frame via templates or OCR."""

    def __init__(self) -> None:
        self._template_cache: dict[tuple[str, bool], np.ndarray] = {}
        self._ocr_engine: object | None = None

    def _get_ocr(self) -> object:
        if self._ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._ocr_engine = RapidOCR()
        return self._ocr_engine

    def _load_template(self, path: str, grayscale: bool) -> np.ndarray:
        key = (path, grayscale)
        if key not in self._template_cache:
            if not Path(path).exists():
                raise FileNotFoundError(f"Template image not found: {path}")
            flag = cv2.IMREAD_GRAYSCALE if grayscale else cv2.IMREAD_COLOR
            img = cv2.imread(path, flag)
            if img is None:
                raise ValueError(f"Failed to read template image: {path}")
            self._template_cache[key] = img
        return self._template_cache[key]

    @staticmethod
    def _crop_region(
        frame: np.ndarray, region: tuple[int, int, int, int] | None
    ) -> tuple[np.ndarray, int, int]:
        if region is None:
            return frame, 0, 0
        rx, ry, rw, rh = region
        fh, fw = frame.shape[:2]
        x1 = max(0, rx)
        y1 = max(0, ry)
        x2 = min(fw, rx + rw)
        y2 = min(fh, ry + rh)
        if x2 <= x1 or y2 <= y1:
            return frame[0:0, 0:0], x1, y1
        return frame[y1:y2, x1:x2], x1, y1

    def match_template(self, frame: np.ndarray, rule: RuleConfig) -> MatchResult | None:
        """Find the best template match in the frame (or ROI) above confidence."""
        assert rule.template is not None
        tpl = self._load_template(rule.template, rule.grayscale)
        roi, ox, oy = self._crop_region(frame, rule.region)

        th, tw = tpl.shape[:2]
        rh, rw = roi.shape[:2]
        if rh < th or rw < tw or rh == 0 or rw == 0:
            return None

        haystack = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if rule.grayscale else roi
        res = cv2.matchTemplate(haystack, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)

        if max_val < rule.confidence:
            return None

        mx, my = ox + int(max_loc[0]), oy + int(max_loc[1])
        return MatchResult(
            rule_name=rule.name,
            x=mx,
            y=my,
            width=tw,
            height=th,
            center_x=mx + tw // 2,
            center_y=my + th // 2,
            confidence=float(max_val),
        )

    def match_template_all(self, frame: np.ndarray, rule: RuleConfig) -> list[MatchResult]:
        """Find all non-overlapping template matches above confidence, sorted best-first."""
        assert rule.template is not None
        tpl = self._load_template(rule.template, rule.grayscale)
        roi, ox, oy = self._crop_region(frame, rule.region)

        th, tw = tpl.shape[:2]
        rh, rw = roi.shape[:2]
        if rh < th or rw < tw or rh == 0 or rw == 0:
            return []

        haystack = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if rule.grayscale else roi
        res = cv2.matchTemplate(haystack, tpl, cv2.TM_CCOEFF_NORMED)

        ys, xs = np.where(res >= rule.confidence)
        if len(xs) == 0:
            return []

        scores = res[ys, xs]
        order = np.argsort(scores)[::-1]

        matches: list[MatchResult] = []
        for idx in order:
            mx = ox + int(xs[idx])
            my = oy + int(ys[idx])
            cand = MatchResult(
                rule_name=rule.name,
                x=mx,
                y=my,
                width=tw,
                height=th,
                center_x=mx + tw // 2,
                center_y=my + th // 2,
                confidence=float(scores[idx]),
            )
            if any(cand.overlaps(kept) for kept in matches):
                continue
            matches.append(cand)
        return matches

    def run_ocr(
        self, frame: np.ndarray, region: tuple[int, int, int, int] | None
    ) -> list[tuple[int, int, int, int, str, float]]:
        """Run OCR on a frame or ROI and return [(x, y, w, h, text, score), ...]."""
        roi, ox, oy = self._crop_region(frame, region)
        if roi.size == 0:
            return []

        ocr = self._get_ocr()
        result, _ = ocr(roi)
        if not result:
            return []

        entries: list[tuple[int, int, int, int, str, float]] = []
        for item in result:
            box, text, score = item[0], str(item[1]), float(item[2])
            xs = [int(pt[0]) for pt in box]
            ys = [int(pt[1]) for pt in box]
            x1, x2 = min(xs) + ox, max(xs) + ox
            y1, y2 = min(ys) + oy, max(ys) + oy
            entries.append((x1, y1, max(1, x2 - x1), max(1, y2 - y1), text, score))
        return entries

    def match_ocr(
        self,
        frame: np.ndarray,
        rule: RuleConfig,
        ocr_cache: dict[tuple[int, int, int, int] | None, list[tuple[int, int, int, int, str, float]]]
        | None = None,
    ) -> list[MatchResult]:
        """Find all OCR matches for a rule in the frame (or ROI)."""
        assert rule.text is not None
        if ocr_cache is not None and rule.region in ocr_cache:
            entries = ocr_cache[rule.region]
        else:
            entries = self.run_ocr(frame, rule.region)
            if ocr_cache is not None:
                ocr_cache[rule.region] = entries

        flags = 0 if rule.case_sensitive else re.IGNORECASE
        pattern = re.compile(rule.text, flags) if rule.regex else None
        needle = rule.text if rule.case_sensitive else rule.text.lower()

        matches: list[MatchResult] = []
        for x, y, w, h, text, score in entries:
            if score < rule.confidence:
                continue
            matched = bool(pattern.search(text)) if pattern else (needle in (text if rule.case_sensitive else text.lower()))
            if not matched:
                continue
            matches.append(
                MatchResult(
                    rule_name=rule.name,
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                    center_x=x + w // 2,
                    center_y=y + h // 2,
                    confidence=score,
                    matched_text=text,
                )
            )
        return matches

    def find_matches(
        self,
        frame: np.ndarray,
        rule: RuleConfig,
        ocr_cache: dict[tuple[int, int, int, int] | None, list[tuple[int, int, int, int, str, float]]]
        | None = None,
    ) -> list[MatchResult]:
        """Find matches for any rule type."""
        if rule.match_type == "template":
            if rule.match_all:
                return self.match_template_all(frame, rule)
            m = self.match_template(frame, rule)
            return [m] if m else []
        return self.match_ocr(frame, rule, ocr_cache=ocr_cache)
