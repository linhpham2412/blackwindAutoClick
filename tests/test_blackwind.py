"""Unit tests for Blackwind AutoClick."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from blackwind.config import (
    AppConfig,
    ConditionConfig,
    RuleConfig,
    ScannerConfig,
    WindowConfig,
    WorkflowActionConfig,
    WorkflowConfig,
    WorkflowTriggerConfig,
    load_config,
)
from blackwind.engine import AutoClickEngine
from blackwind.recognizer import ElementRecognizer


class TestConfigAndRecognizer(unittest.TestCase):
    def test_load_example_config(self) -> None:
        cfg = load_config("config.example.yaml")
        self.assertEqual(cfg.window.title, "Notepad")
        self.assertTrue(cfg.window.restore_if_minimized)
        self.assertEqual(len(cfg.rules), 5)
        self.assertEqual(cfg.rules[0].action, "blocker")
        self.assertEqual(cfg.rules[2].input_value, "PlayerOne")

    def test_template_matching_and_roi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpl_path = Path(tmp) / "btn.png"
            frame = np.zeros((200, 300, 3), dtype=np.uint8)
            # Draw a distinct colored button at (120, 80) size 40x20
            cv2.rectangle(frame, (120, 80), (160, 100), (20, 200, 50), -1)
            cv2.circle(frame, (140, 90), 5, (255, 255, 255), -1)
            tpl = frame[80:100, 120:160].copy()
            cv2.imwrite(str(tpl_path), tpl)

            rec = ElementRecognizer()
            rule = RuleConfig(
                name="find_btn",
                match_type="template",
                action="click",
                template=str(tpl_path),
                confidence=0.9,
                region=(100, 60, 100, 80),
            )
            matches = rec.find_matches(frame, rule)
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].x, 120)
            self.assertEqual(matches[0].y, 80)
            self.assertEqual(matches[0].center_x, 140)
            self.assertEqual(matches[0].center_y, 90)


class TestPriorityEngine(unittest.TestCase):
    def _make_frame_and_templates(self, tmp_dir: str) -> tuple[np.ndarray, Path, Path]:
        frame = np.zeros((200, 300, 3), dtype=np.uint8)
        # Button A at (20, 20)
        cv2.rectangle(frame, (20, 20), (60, 50), (0, 255, 0), -1)
        cv2.line(frame, (20, 20), (60, 50), (255, 0, 0), 2)
        tpl_a = Path(tmp_dir) / "a.png"
        cv2.imwrite(str(tpl_a), frame[20:50, 20:60])

        # Button B at (150, 100)
        cv2.rectangle(frame, (150, 100), (200, 140), (0, 0, 255), -1)
        cv2.circle(frame, (175, 120), 8, (255, 255, 0), -1)
        tpl_b = Path(tmp_dir) / "b.png"
        cv2.imwrite(str(tpl_b), frame[100:140, 150:200])
        return frame, tpl_a, tpl_b

    def test_priority_and_ignore_and_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame, tpl_a, tpl_b = self._make_frame_and_templates(tmp)
            cfg = AppConfig(
                window=WindowConfig(title="Dummy"),
                rules=[
                    RuleConfig(
                        name="low_btn",
                        match_type="template",
                        action="click",
                        template=str(tpl_a),
                        priority=10,
                        cooldown_sec=5.0,
                    ),
                    RuleConfig(
                        name="high_input",
                        match_type="template",
                        action="input_text",
                        template=str(tpl_b),
                        input_value="hello",
                        priority=50,
                        cooldown_sec=5.0,
                    ),
                ],
                base_dir=Path(tmp),
            )
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", return_value=frame),
                patch("blackwind.engine.background_input_text", return_value=True) as mock_input,
                patch("blackwind.engine.background_click", return_value=True) as mock_click,
            ):
                # Cycle 1: higher priority input_text fires
                self.assertTrue(engine.run_once(12345))
                mock_input.assert_called_once()
                mock_click.assert_not_called()

                # Cycle 2: high_input is on cooldown, so low_btn fires
                self.assertTrue(engine.run_once(12345))
                mock_click.assert_called_once()

    def test_ignore_blocks_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame, tpl_a, _ = self._make_frame_and_templates(tmp)
            cfg = AppConfig(
                window=WindowConfig(title="Dummy"),
                rules=[
                    RuleConfig(
                        name="ignore_a",
                        match_type="template",
                        action="ignore",
                        template=str(tpl_a),
                        priority=90,
                    ),
                    RuleConfig(
                        name="click_a",
                        match_type="template",
                        action="click",
                        template=str(tpl_a),
                        priority=50,
                    ),
                ],
                base_dir=Path(tmp),
            )
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", return_value=frame),
                patch("blackwind.engine.background_click", return_value=True) as mock_click,
            ):
                self.assertFalse(engine.run_once(12345))
                mock_click.assert_not_called()

    def test_delay_sec_waits_before_acting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame, tpl_a, _ = self._make_frame_and_templates(tmp)
            cfg = AppConfig(
                window=WindowConfig(title="Dummy"),
                scanner=ScannerConfig(delay_sec=2.0),
                rules=[
                    RuleConfig(
                        name="delayed_a",
                        match_type="template",
                        action="click",
                        template=str(tpl_a),
                        priority=50,
                    )
                ],
                base_dir=Path(tmp),
            )
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", return_value=frame),
                patch("blackwind.engine.background_click", return_value=True) as mock_click,
                patch("blackwind.engine.time.monotonic", side_effect=[100.0, 101.0, 102.5, 102.5]),
            ):
                # First seen at t=100.0 -> waits
                self.assertFalse(engine.run_once(12345))
                # At t=101.0 -> still waiting
                self.assertFalse(engine.run_once(12345))
                # At t=102.5 -> delay elapsed, fires
                self.assertTrue(engine.run_once(12345))
                mock_click.assert_called_once()

    def test_match_all_clicks_multiple_elements(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame = np.zeros((200, 300, 3), dtype=np.uint8)
            # Draw two identical distinct icons
            for x0, y0 in [(20, 20), (160, 100)]:
                cv2.rectangle(frame, (x0, y0), (x0 + 30, y0 + 30), (0, 255, 0), -1)
                cv2.circle(frame, (x0 + 15, y0 + 15), 6, (255, 0, 0), -1)
            tpl_path = Path(tmp) / "dup.png"
            cv2.imwrite(str(tpl_path), frame[20:50, 20:50])

            cfg = AppConfig(
                window=WindowConfig(title="Dummy"),
                rules=[
                    RuleConfig(
                        name="click_all_dups",
                        match_type="template",
                        action="click",
                        template=str(tpl_path),
                        match_all=True,
                        priority=50,
                    )
                ],
                base_dir=Path(tmp),
            )
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", return_value=frame),
                patch("blackwind.engine.background_click", return_value=True) as mock_click,
            ):
                self.assertTrue(engine.run_once(12345))
                self.assertEqual(mock_click.call_count, 2)

    def test_offset_clicks_outside_element_and_clamps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame, tpl_a, _ = self._make_frame_and_templates(tmp)
            # tpl_a center is (40, 35); offset [100, 80] -> (140, 115) outside (20..60, 20..50)
            cfg = AppConfig(
                window=WindowConfig(title="Dummy"),
                rules=[
                    RuleConfig(
                        name="click_outside_a",
                        match_type="template",
                        action="click",
                        template=str(tpl_a),
                        offset=(100, 80),
                        priority=50,
                    )
                ],
                base_dir=Path(tmp),
            )
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", return_value=frame),
                patch("blackwind.engine.background_click", return_value=True) as mock_click,
            ):
                self.assertTrue(engine.run_once(12345))
                mock_click.assert_called_once_with(12345, 140, 115, button="left")


class TestWorkflows(unittest.TestCase):
    def _make_two_frames(self, tmp_dir: str) -> tuple[np.ndarray, np.ndarray, Path, Path]:
        frame1 = np.zeros((200, 300, 3), dtype=np.uint8)
        cv2.rectangle(frame1, (20, 20), (60, 50), (0, 255, 0), -1)
        cv2.line(frame1, (20, 20), (60, 50), (255, 0, 0), 2)
        tpl1 = Path(tmp_dir) / "step1.png"
        cv2.imwrite(str(tpl1), frame1[20:50, 20:60])

        frame2 = np.zeros((200, 300, 3), dtype=np.uint8)
        cv2.rectangle(frame2, (150, 100), (200, 140), (0, 0, 255), -1)
        cv2.circle(frame2, (175, 120), 8, (255, 255, 0), -1)
        tpl2 = Path(tmp_dir) / "step2.png"
        cv2.imwrite(str(tpl2), frame2[100:140, 150:200])
        return frame1, frame2, tpl1, tpl2

    def test_time_triggered_workflow_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame1, _, _, _ = self._make_two_frames(tmp)
            wf = WorkflowConfig(
                name="time_wf",
                trigger=WorkflowTriggerConfig(type="time", every_sec=10.0, run_on_start=False),
                actions=[
                    WorkflowActionConfig(type="click", point=(50, 60)),
                    WorkflowActionConfig(type="wait", seconds=0.01),
                    WorkflowActionConfig(type="input_text", point=(80, 90), input_value="abc"),
                ],
            )
            cfg = AppConfig(window=WindowConfig(title="Dummy"), workflows=[wf], base_dir=Path(tmp))
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", return_value=frame1),
                patch("blackwind.workflow.capture_client_frame", return_value=frame1),
                patch("blackwind.workflow.background_click", return_value=True) as mock_click,
                patch("blackwind.workflow.background_input_text", return_value=True) as mock_input,
                patch("blackwind.engine.time.monotonic", side_effect=[100.0, 105.0, 110.5, 110.5]),
            ):
                # t=100: initializes timer, does not run yet
                self.assertFalse(engine.run_once(12345))
                # t=105: only 5s elapsed < 10s
                self.assertFalse(engine.run_once(12345))
                # t=110.5: >= 10s -> triggers and executes both actions
                self.assertTrue(engine.run_once(12345))
                mock_click.assert_called_once_with(12345, 50, 60, button="left")
                mock_input.assert_called_once()

    def test_condition_and_sequence_workflows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frame1, frame2, tpl1, tpl2 = self._make_two_frames(tmp)
            seq_wf = WorkflowConfig(
                name="seq_wf",
                trigger=WorkflowTriggerConfig(
                    type="sequence",
                    timeout_sec=10.0,
                    steps=[
                        ConditionConfig(match_type="template", template=str(tpl1)),
                        ConditionConfig(match_type="template", template=str(tpl2)),
                    ],
                ),
                actions=[
                    WorkflowActionConfig(type="click", match_type="template", template=str(tpl2)),
                ],
            )
            cfg = AppConfig(window=WindowConfig(title="Dummy"), workflows=[seq_wf], base_dir=Path(tmp))
            engine = AutoClickEngine(cfg)

            with (
                patch("blackwind.engine.ensure_capturable", return_value=True),
                patch("blackwind.engine.capture_client_frame", side_effect=[frame1, frame2]),
                patch("blackwind.workflow.background_click", return_value=True) as mock_click,
            ):
                # Frame 1 advances sequence to step 1/2
                self.assertFalse(engine.run_once(12345))
                mock_click.assert_not_called()
                # Frame 2 completes sequence and runs action
                self.assertTrue(engine.run_once(12345))
                mock_click.assert_called_once_with(12345, 175, 120, button="left")


if __name__ == "__main__":
    unittest.main()
