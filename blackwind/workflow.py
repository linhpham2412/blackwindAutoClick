"""Workflow trigger evaluation (time, condition, sequence) and action list execution."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

import numpy as np

from blackwind.config import (
    AppConfig,
    ConditionConfig,
    WorkflowActionConfig,
    WorkflowConfig,
)
from blackwind.recognizer import ElementRecognizer, MatchResult
from blackwind.win32_input import (
    background_click,
    background_input_text,
    send_input_batch,
    send_input_click,
    send_input_text,
)
from blackwind.win32_window import capture_client_frame, ensure_capturable

logger = logging.getLogger("blackwind")


class WorkflowRunner:
    """Evaluates workflow triggers and executes multi-step action lists."""

    def __init__(self, config: AppConfig, recognizer: ElementRecognizer, stop_event: threading.Event) -> None:
        self.config = config
        self.recognizer = recognizer
        self.stop_event = stop_event
        self._workflows = sorted(
            (w for w in config.workflows if w.enabled),
            key=lambda w: w.priority,
            reverse=True,
        )
        self._last_run: dict[str, float] = {}
        self._completed_once: set[str] = set()
        self._time_initialized: dict[str, float] = {}
        self._last_at_date: dict[str, str] = {}
        self._cond_hold_start: dict[str, float] = {}
        self._seq_state: dict[str, tuple[int, float]] = {}  # name -> (step_idx, last_step_time)

    def _check_condition(self, frame: np.ndarray, cond: ConditionConfig, ocr_cache: dict) -> bool:
        matches = self.recognizer.find_matches(frame, cond.to_rule(), ocr_cache=ocr_cache)
        found = len(matches) > 0
        return found if cond.present else not found

    def _is_triggered(self, wf: WorkflowConfig, frame: np.ndarray, ocr_cache: dict, now: float) -> bool:
        if wf.run_once and wf.name in self._completed_once:
            return False
        last = self._last_run.get(wf.name)
        if last is not None and (now - last) < wf.cooldown_sec:
            return False

        trig = wf.trigger
        if trig.type == "time":
            if trig.at_time:
                dt = datetime.now()
                today = dt.strftime("%Y-%m-%d")
                if self._last_at_date.get(wf.name) == today:
                    return False
                fmt = "%H:%M:%S" if trig.at_time.count(":") == 2 else "%H:%M"
                target_t = datetime.strptime(trig.at_time, fmt).time()
                if dt.time() >= target_t:
                    self._last_at_date[wf.name] = today
                    return True
                return False

            if trig.every_sec is not None:
                if wf.name not in self._time_initialized:
                    self._time_initialized[wf.name] = now
                    if trig.run_on_start:
                        return True
                    return False
                anchor = last if last is not None else self._time_initialized[wf.name]
                return (now - anchor) >= trig.every_sec
            return False

        if trig.type == "condition":
            all_ok = all(self._check_condition(frame, c, ocr_cache) for c in trig.all_conditions) if trig.all_conditions else True
            any_ok = any(self._check_condition(frame, c, ocr_cache) for c in trig.any_conditions) if trig.any_conditions else True
            cond_met = all_ok and any_ok
            if not cond_met:
                self._cond_hold_start.pop(wf.name, None)
                return False
            if trig.hold_sec > 0:
                start = self._cond_hold_start.get(wf.name)
                if start is None:
                    self._cond_hold_start[wf.name] = now
                    return False
                if (now - start) < trig.hold_sec:
                    return False
            self._cond_hold_start.pop(wf.name, None)
            return True

        if trig.type == "sequence":
            steps = trig.steps
            if not steps:
                return False
            step_idx, last_t = self._seq_state.get(wf.name, (0, now))
            if step_idx > 0 and (now - last_t) > trig.timeout_sec:
                step_idx = 0

            if self._check_condition(frame, steps[step_idx], ocr_cache):
                step_idx += 1
                if step_idx >= len(steps):
                    self._seq_state.pop(wf.name, None)
                    return True
                self._seq_state[wf.name] = (step_idx, now)
                logger.debug("Workflow '%s' sequence advanced to step %d/%d.", wf.name, step_idx, len(steps))
            else:
                self._seq_state[wf.name] = (step_idx, last_t)
            return False

        return False

    def _find_action_target(
        self, hwnd: int, action: WorkflowActionConfig, initial_frame: np.ndarray | None
    ) -> tuple[int, int, np.ndarray | None] | None:
        if action.point is not None:
            frame = initial_frame if initial_frame is not None else capture_client_frame(hwnd)
            if frame is None:
                return None
            fh, fw = frame.shape[:2]
            tx = max(0, min(fw - 1, action.point[0] + action.offset[0]))
            ty = max(0, min(fh - 1, action.point[1] + action.offset[1]))
            return tx, ty, frame

        if action.match_type is None:
            return None

        deadline = time.monotonic() + max(0.0, action.wait_timeout_sec)
        frame = initial_frame
        rule = action.to_rule()
        while not self.stop_event.is_set():
            if frame is None:
                if not ensure_capturable(hwnd, self.config.window.restore_if_minimized):
                    return None
                frame = capture_client_frame(hwnd)
            if frame is not None:
                matches: list[MatchResult] = self.recognizer.find_matches(frame, rule)
                if matches:
                    m = matches[0]
                    fh, fw = frame.shape[:2]
                    tx = max(0, min(fw - 1, m.center_x + action.offset[0]))
                    ty = max(0, min(fh - 1, m.center_y + action.offset[1]))
                    return tx, ty, frame
            if time.monotonic() >= deadline:
                return None
            frame = None
            self.stop_event.wait(0.2)
        return None

    def _wait_for_condition(self, hwnd: int, action: WorkflowActionConfig) -> bool:
        if action.match_type is None:
            return True
        cond = ConditionConfig(
            match_type=action.match_type,
            present=action.present,
            template=action.template,
            confidence=action.confidence,
            grayscale=action.grayscale,
            text=action.text,
            regex=action.regex,
            case_sensitive=action.case_sensitive,
            region=action.region,
        )
        deadline = time.monotonic() + max(0.0, action.wait_timeout_sec)
        while not self.stop_event.is_set():
            if ensure_capturable(hwnd, self.config.window.restore_if_minimized):
                frame = capture_client_frame(hwnd)
                if frame is not None and self._check_condition(frame, cond, {}):
                    return True
            if time.monotonic() >= deadline:
                return False
            self.stop_event.wait(0.2)
        return False

    def execute_workflow(self, hwnd: int, wf: WorkflowConfig, trigger_frame: np.ndarray) -> bool:
        """Execute a workflow's action list sequentially."""
        logger.info("[WORKFLOW %s] Triggered (%s), running %d action(s).", wf.name, wf.trigger.type, len(wf.actions))
        self._last_run[wf.name] = time.monotonic()
        if wf.run_once:
            self._completed_once.add(wf.name)

        for idx, act in enumerate(wf.actions):
            if self.stop_event.is_set():
                return False

            if act.type == "wait":
                if act.seconds > 0:
                    self.stop_event.wait(act.seconds)
                continue

            if act.type == "wait_for":
                ok = self._wait_for_condition(hwnd, act)
                if not ok and not act.optional:
                    logger.warning("[WORKFLOW %s] Step %d wait_for timed out; aborting.", wf.name, idx)
                    return False
                continue

            target = self._find_action_target(hwnd, act, trigger_frame if idx == 0 else None)
            if target is None:
                if act.optional:
                    logger.debug("[WORKFLOW %s] Optional step %d target not found; skipping.", wf.name, idx)
                    continue
                logger.warning("[WORKFLOW %s] Step %d target not found; aborting.", wf.name, idx)
                return False

            tx, ty, _ = target
            if act.type == "click":
                if self.config.scanner.input_mode == "send_input":
                    with send_input_batch(
                        hwnd,
                        activate_window=self.config.scanner.activate_window,
                        restore_cursor=self.config.scanner.restore_cursor,
                        restore_focus=self.config.scanner.restore_focus,
                    ):
                        ok = send_input_click(
                            hwnd,
                            tx,
                            ty,
                            button=act.button,
                            restore_cursor=False,
                            restore_focus=False,
                            skip_if_covered=not self.config.scanner.activate_window,
                        )
                else:
                    ok = background_click(hwnd, tx, ty, button=act.button)

                if not ok and not act.optional:
                    logger.warning("[WORKFLOW %s] Step %d click failed; aborting.", wf.name, idx)
                    return False
                logger.info("[WORKFLOW %s] Step %d clicked (%d, %d).", wf.name, idx, tx, ty)

            elif act.type == "input_text":
                if self.config.scanner.input_mode == "send_input":
                    with send_input_batch(
                        hwnd,
                        activate_window=self.config.scanner.activate_window,
                        restore_cursor=self.config.scanner.restore_cursor,
                        restore_focus=self.config.scanner.restore_focus,
                    ):
                        ok = send_input_text(
                            hwnd,
                            tx,
                            ty,
                            text=act.input_value,
                            clear_first=act.clear_first,
                            press_enter=act.press_enter,
                            restore_cursor=False,
                            restore_focus=False,
                            skip_if_covered=not self.config.scanner.activate_window,
                        )
                else:
                    ok = background_input_text(
                        hwnd,
                        tx,
                        ty,
                        text=act.input_value,
                        clear_first=act.clear_first,
                        press_enter=act.press_enter,
                    )

                if not ok and not act.optional:
                    logger.warning("[WORKFLOW %s] Step %d input_text failed; aborting.", wf.name, idx)
                    return False
                logger.info("[WORKFLOW %s] Step %d input_text at (%d, %d).", wf.name, idx, tx, ty)

        return True

    def run_once(self, hwnd: int, frame: np.ndarray, ocr_cache: dict, now: float) -> bool:
        """Evaluate all enabled workflows and run the highest-priority triggered one."""
        for wf in self._workflows:
            if self._is_triggered(wf, frame, ocr_cache, now):
                self.execute_workflow(hwnd, wf, frame)
                return True
        return False
