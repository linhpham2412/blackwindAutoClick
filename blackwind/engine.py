"""Priority-based autoclicker scan and action execution engine."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import cv2
import numpy as np

from blackwind.config import AppConfig, RuleConfig
from blackwind.hotkey import HotkeyListener
from blackwind.recognizer import ElementRecognizer, MatchResult
from blackwind.win32_input import (
    background_click,
    background_input_text,
    send_input_batch,
    send_input_click,
    send_input_text,
)
from blackwind.win32_window import capture_client_frame, ensure_capturable, find_window
from blackwind.workflow import WorkflowRunner

logger = logging.getLogger("blackwind")


class AutoClickEngine:
    """Scans a target window in the background and executes prioritized rules."""

    def __init__(self, config: AppConfig, debug: bool = False) -> None:
        self.config = config
        self.debug = debug
        self.recognizer = ElementRecognizer()
        self._last_fired: dict[str, float] = {}
        self._first_seen: dict[str, float] = {}
        self._paused = False
        self._stop_event = threading.Event()
        self.workflow_runner = WorkflowRunner(config, self.recognizer, self._stop_event)

        self._blocker_rules = sorted(
            (r for r in config.rules if r.action == "blocker"),
            key=lambda r: r.priority,
            reverse=True,
        )
        self._ignore_rules = sorted(
            (r for r in config.rules if r.action == "ignore"),
            key=lambda r: r.priority,
            reverse=True,
        )
        self._action_rules = sorted(
            (r for r in config.rules if r.action in ("click", "input_text")),
            key=lambda r: r.priority,
            reverse=True,
        )

    def toggle_pause(self) -> None:
        self._paused = not self._paused
        state = "PAUSED" if self._paused else "RESUMED"
        logger.info("Scanner %s via hotkey.", state)

    def stop(self) -> None:
        logger.info("Stop requested.")
        self._stop_event.set()

    def _on_cooldown(self, rule: RuleConfig, now: float) -> bool:
        last = self._last_fired.get(rule.name)
        if last is None:
            return False
        return (now - last) < rule.cooldown_sec

    def _save_debug_frame(
        self,
        frame: np.ndarray,
        ignored: list[MatchResult],
        chosen: MatchResult | None,
        target_pt: tuple[int, int] | None,
    ) -> None:
        debug_dir = Path(self.config.scanner.debug_dir)
        if not debug_dir.is_absolute():
            debug_dir = self.config.base_dir / debug_dir
        debug_dir.mkdir(parents=True, exist_ok=True)

        canvas = frame.copy()
        for m in ignored:
            cv2.rectangle(canvas, (m.x, m.y), (m.x + m.width, m.y + m.height), (0, 0, 255), 2)
            cv2.putText(
                canvas,
                f"IGNORE:{m.rule_name}",
                (m.x, max(12, m.y - 4)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 0, 255),
                1,
            )
        if chosen is not None:
            cv2.rectangle(
                canvas,
                (chosen.x, chosen.y),
                (chosen.x + chosen.width, chosen.y + chosen.height),
                (0, 255, 0),
                2,
            )
            cv2.putText(
                canvas,
                f"{chosen.rule_name} ({chosen.confidence:.2f})",
                (chosen.x, max(12, chosen.y - 4)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 0),
                1,
            )
        if target_pt is not None:
            cv2.circle(canvas, target_pt, 6, (255, 255, 0), -1)

        out_path = debug_dir / "latest_scan.png"
        cv2.imwrite(str(out_path), canvas)

    def run_once(self, hwnd: int) -> bool:
        """Run a single scan-and-act cycle. Returns True if an action was executed."""
        if not ensure_capturable(hwnd, self.config.window.restore_if_minimized):
            logger.debug("Target window is minimized or unavailable; skipping cycle.")
            return False

        frame = capture_client_frame(hwnd)
        if frame is None:
            logger.warning("Failed to capture frame from hwnd=%s.", hwnd)
            return False

        ocr_cache: dict = {}

        # 1. Blocker rules: if any blocker is visible, skip the entire cycle
        for rule in self._blocker_rules:
            if self.recognizer.find_matches(frame, rule, ocr_cache=ocr_cache):
                logger.info("Blocker '%s' detected; skipping cycle.", rule.name)
                return False

        # 2. Ignore rules: collect bounding boxes that must NOT be clicked
        ignored_matches: list[MatchResult] = []
        for rule in self._ignore_rules:
            ignored_matches.extend(self.recognizer.find_matches(frame, rule, ocr_cache=ocr_cache))

        now = time.monotonic()
        if self.workflow_runner.run_once(hwnd, frame, ocr_cache, now):
            return True

        acted_any = False
        batch_entered = False

        with ExitStack() as stack:
            # 3. Action rules in descending priority order
            for rule in self._action_rules:
                if self._on_cooldown(rule, now):
                    continue

                candidates = self.recognizer.find_matches(frame, rule, ocr_cache=ocr_cache)
                if not candidates:
                    self._first_seen.pop(rule.name, None)
                    continue

                delay = rule.delay_sec if rule.delay_sec is not None else self.config.scanner.delay_sec
                if delay > 0:
                    first_t = self._first_seen.get(rule.name)
                    if first_t is None:
                        self._first_seen[rule.name] = now
                        logger.debug("'%s' appeared; waiting %.2fs before action.", rule.name, delay)
                        continue
                    if (now - first_t) < delay:
                        continue

                fh, fw = frame.shape[:2]
                acted_this_rule = False
                for match in candidates:
                    tx = max(0, min(fw - 1, match.center_x + rule.offset[0]))
                    ty = max(0, min(fh - 1, match.center_y + rule.offset[1]))

                    # Skip if target point or box overlaps an ignored element
                    if any(ig.contains_point(tx, ty) or match.overlaps(ig) for ig in ignored_matches):
                        logger.debug("Skipping '%s' at (%d, %d) — overlaps ignored element.", rule.name, tx, ty)
                        continue

                    if self.config.scanner.input_mode == "send_input" and not batch_entered:
                        stack.enter_context(
                            send_input_batch(
                                hwnd,
                                activate_window=self.config.scanner.activate_window,
                                restore_cursor=self.config.scanner.restore_cursor,
                                restore_focus=self.config.scanner.restore_focus,
                            )
                        )
                        batch_entered = True

                    if rule.action == "click":
                        if self.config.scanner.input_mode == "send_input":
                            ok = send_input_click(
                                hwnd,
                                tx,
                                ty,
                                button=rule.button,
                                restore_cursor=False,
                                restore_focus=False,
                                skip_if_covered=not self.config.scanner.activate_window,
                            )
                        else:
                            ok = background_click(hwnd, tx, ty, button=rule.button)
                        if ok:
                            acted_any = True
                            acted_this_rule = True
                            self._last_fired[rule.name] = time.monotonic()
                            self._first_seen.pop(rule.name, None)
                            logger.info(
                                "[PRIORITY %d] Clicked '%s' (%s, %s) at (%d, %d) conf=%.2f",
                                rule.priority,
                                rule.name,
                                rule.button,
                                self.config.scanner.input_mode,
                                tx,
                                ty,
                                match.confidence,
                            )
                            if self.debug:
                                self._save_debug_frame(frame, ignored_matches, match, (tx, ty))
                            if not rule.match_all:
                                break
                            time.sleep(0.06)

                    elif rule.action == "input_text":
                        if self.config.scanner.input_mode == "send_input":
                            ok = send_input_text(
                                hwnd,
                                tx,
                                ty,
                                text=rule.input_value,
                                clear_first=rule.clear_first,
                                press_enter=rule.press_enter,
                                restore_cursor=False,
                                restore_focus=False,
                                skip_if_covered=not self.config.scanner.activate_window,
                            )
                        else:
                            ok = background_input_text(
                                hwnd,
                                tx,
                                ty,
                                text=rule.input_value,
                                clear_first=rule.clear_first,
                                press_enter=rule.press_enter,
                            )
                        if ok:
                            acted_any = True
                            acted_this_rule = True
                            self._last_fired[rule.name] = time.monotonic()
                            self._first_seen.pop(rule.name, None)
                            logger.info(
                                "[PRIORITY %d] Input text into '%s' (%s) at (%d, %d) conf=%.2f",
                                rule.priority,
                                rule.name,
                                self.config.scanner.input_mode,
                                tx,
                                ty,
                                match.confidence,
                            )
                            if self.debug:
                                self._save_debug_frame(frame, ignored_matches, match, (tx, ty))
                            if not rule.match_all:
                                break
                            time.sleep(0.06)

                if acted_this_rule and not self.config.scanner.act_on_all:
                    return True

        if self.debug and ignored_matches and not acted_any:
            self._save_debug_frame(frame, ignored_matches, None, None)
        return acted_any

    def run(self) -> None:
        """Start the continuous scan loop until stopped."""
        win = find_window(self.config.window)
        if win is None:
            raise RuntimeError(
                "Target window not found. Run 'python -m blackwind list-windows' to inspect available windows."
            )

        logger.info(
            "Attached to window: '%s' (hwnd=%s, process=%s, minimized=%s)",
            win.title,
            win.hwnd,
            win.process_name,
            win.is_minimized,
        )
        logger.info(
            "Hotkeys: Pause/Resume=%s | Stop=%s",
            self.config.scanner.pause_hotkey,
            self.config.scanner.stop_hotkey,
        )

        hotkeys = HotkeyListener(
            {
                self.config.scanner.pause_hotkey: self.toggle_pause,
                self.config.scanner.stop_hotkey: self.stop,
            }
        )
        hotkeys.start()

        try:
            while not self._stop_event.is_set():
                if not self._paused:
                    # Re-verify window exists; re-find if closed & reopened
                    current = find_window(self.config.window)
                    if current is not None:
                        win = current
                        self.run_once(win.hwnd)
                    else:
                        logger.debug("Waiting for target window to appear...")
                self._stop_event.wait(self.config.scanner.interval_sec)
        except KeyboardInterrupt:
            logger.info("Interrupted by user.")
        finally:
            hotkeys.stop()
