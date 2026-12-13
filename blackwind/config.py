"""Configuration schema and YAML loader for Blackwind AutoClick."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

MatchType = Literal["template", "ocr"]
ActionType = Literal["click", "input_text", "ignore", "blocker"]
ButtonType = Literal["left", "right", "double"]
InputMode = Literal["post_message", "send_input"]
TriggerType = Literal["time", "condition", "sequence"]
WorkflowActionType = Literal["click", "input_text", "wait", "wait_for"]


@dataclass
class WindowConfig:
    """Target window selection and restore behavior."""

    title: str | None = None
    title_regex: str | None = None
    process_name: str | None = None
    hwnd: int | None = None
    restore_if_minimized: bool = True


@dataclass
class ScannerConfig:
    """Scanner loop timing, hotkeys, and debug output."""

    interval_sec: float = 0.5
    pause_hotkey: str = "F8"
    stop_hotkey: str = "F9"
    debug_dir: str = "debug_frames"
    input_mode: InputMode = "post_message"
    activate_window: bool = True
    restore_cursor: bool = True
    restore_focus: bool = True
    delay_sec: float = 0.0
    act_on_all: bool = False


@dataclass
class RuleConfig:
    """A single element recognition and action rule."""

    name: str
    match_type: MatchType
    action: ActionType
    priority: int = 0
    cooldown_sec: float = 1.0
    delay_sec: float | None = None
    match_all: bool = False
    # Template matching options
    template: str | None = None
    confidence: float = 0.85
    grayscale: bool = False
    # OCR matching options
    text: str | None = None
    regex: bool = False
    case_sensitive: bool = False
    # Click options
    button: ButtonType = "left"
    offset: tuple[int, int] = (0, 0)
    # Text input options
    input_value: str = ""
    clear_first: bool = True
    press_enter: bool = False
    # Optional search ROI [x, y, width, height] in window client coordinates
    region: tuple[int, int, int, int] | None = None


@dataclass
class ConditionConfig:
    """Element visibility condition for workflow triggers or wait_for steps."""

    match_type: MatchType
    present: bool = True
    template: str | None = None
    confidence: float = 0.85
    grayscale: bool = False
    text: str | None = None
    regex: bool = False
    case_sensitive: bool = False
    region: tuple[int, int, int, int] | None = None

    def to_rule(self, name: str = "_cond") -> RuleConfig:
        """Convert condition to a RuleConfig for ElementRecognizer."""
        return RuleConfig(
            name=name,
            match_type=self.match_type,
            action="click",
            template=self.template,
            confidence=self.confidence,
            grayscale=self.grayscale,
            text=self.text,
            regex=self.regex,
            case_sensitive=self.case_sensitive,
            region=self.region,
        )


@dataclass
class WorkflowTriggerConfig:
    """Trigger definition for a workflow (time, condition, or sequence)."""

    type: TriggerType
    # Time trigger options
    every_sec: float | None = None
    at_time: str | None = None
    run_on_start: bool = False
    # Condition trigger options
    all_conditions: list[ConditionConfig] = field(default_factory=list)
    any_conditions: list[ConditionConfig] = field(default_factory=list)
    hold_sec: float = 0.0
    # Sequence trigger options
    steps: list[ConditionConfig] = field(default_factory=list)
    timeout_sec: float = 15.0


@dataclass
class WorkflowActionConfig:
    """A single step in a workflow's action list."""

    type: WorkflowActionType
    # Optional fixed client coordinates [x, y]
    point: tuple[int, int] | None = None
    # Optional dynamic element target
    match_type: MatchType | None = None
    template: str | None = None
    confidence: float = 0.85
    grayscale: bool = False
    text: str | None = None
    regex: bool = False
    case_sensitive: bool = False
    offset: tuple[int, int] = (0, 0)
    region: tuple[int, int, int, int] | None = None
    # Click options
    button: ButtonType = "left"
    # Input text options
    input_value: str = ""
    clear_first: bool = True
    press_enter: bool = False
    # Wait / WaitFor options
    seconds: float = 0.0
    present: bool = True
    wait_timeout_sec: float = 0.0
    optional: bool = False

    def to_rule(self, name: str = "_wf_step") -> RuleConfig:
        """Convert dynamic target fields to a RuleConfig for ElementRecognizer."""
        assert self.match_type is not None
        return RuleConfig(
            name=name,
            match_type=self.match_type,
            action="click",
            template=self.template,
            confidence=self.confidence,
            grayscale=self.grayscale,
            text=self.text,
            regex=self.regex,
            case_sensitive=self.case_sensitive,
            offset=self.offset,
            region=self.region,
        )


@dataclass
class WorkflowConfig:
    """A triggered multi-step workflow."""

    name: str
    trigger: WorkflowTriggerConfig
    actions: list[WorkflowActionConfig] = field(default_factory=list)
    enabled: bool = True
    priority: int = 60
    cooldown_sec: float = 1.0
    run_once: bool = False


@dataclass
class AppConfig:
    """Top-level application configuration."""

    window: WindowConfig = field(default_factory=WindowConfig)
    scanner: ScannerConfig = field(default_factory=ScannerConfig)
    rules: list[RuleConfig] = field(default_factory=list)
    workflows: list[WorkflowConfig] = field(default_factory=list)
    base_dir: Path = field(default_factory=Path.cwd)


def _parse_region(raw: object, rule_name: str) -> tuple[int, int, int, int] | None:
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise ValueError(f"Rule '{rule_name}': region must be [x, y, width, height].")
    return (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))


def _parse_offset(raw: object, rule_name: str) -> tuple[int, int]:
    if raw is None:
        return (0, 0)
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ValueError(f"Rule '{rule_name}': offset must be [dx, dy].")
    return (int(raw[0]), int(raw[1]))


def _resolve_template(raw_path: object, base_dir: Path, ctx: str) -> str:
    if not raw_path:
        raise ValueError(f"{ctx}: template path is required for match_type='template'.")
    resolved = Path(str(raw_path))
    if not resolved.is_absolute():
        resolved = (base_dir / resolved).resolve()
    return str(resolved)


def _parse_condition(item: dict, base_dir: Path, ctx: str) -> ConditionConfig:
    match_type = item.get("match_type")
    if match_type not in ("template", "ocr"):
        raise ValueError(f"{ctx}: match_type must be 'template' or 'ocr'.")
    tpl = _resolve_template(item.get("template"), base_dir, ctx) if match_type == "template" else None
    text_q = item.get("text")
    if match_type == "ocr" and not text_q:
        raise ValueError(f"{ctx}: 'text' is required for match_type='ocr'.")
    return ConditionConfig(
        match_type=match_type,
        present=bool(item.get("present", True)),
        template=tpl,
        confidence=float(item.get("confidence", 0.5 if match_type == "ocr" else 0.85)),
        grayscale=bool(item.get("grayscale", False)),
        text=str(text_q) if text_q is not None else None,
        regex=bool(item.get("regex", False)),
        case_sensitive=bool(item.get("case_sensitive", False)),
        region=_parse_region(item.get("region"), ctx),
    )


def _parse_workflows(raw_list: list, base_dir: Path) -> list[WorkflowConfig]:
    workflows: list[WorkflowConfig] = []
    for idx, wf in enumerate(raw_list):
        name = str(wf.get("name") or f"workflow_{idx}")
        trig_raw = wf.get("trigger") or {}
        trig_type = trig_raw.get("type")
        if trig_type not in ("time", "condition", "sequence"):
            raise ValueError(f"Workflow '{name}': trigger.type must be 'time', 'condition', or 'sequence'.")

        all_conds = [
            _parse_condition(c, base_dir, f"Workflow '{name}' trigger.all[{i}]")
            for i, c in enumerate(trig_raw.get("all") or [])
        ]
        any_conds = [
            _parse_condition(c, base_dir, f"Workflow '{name}' trigger.any[{i}]")
            for i, c in enumerate(trig_raw.get("any") or [])
        ]
        seq_steps = [
            _parse_condition(c, base_dir, f"Workflow '{name}' trigger.steps[{i}]")
            for i, c in enumerate(trig_raw.get("steps") or [])
        ]

        if trig_type == "time" and not trig_raw.get("every_sec") and not trig_raw.get("at_time"):
            raise ValueError(f"Workflow '{name}': time trigger requires 'every_sec' or 'at_time'.")
        if trig_type == "condition" and not all_conds and not any_conds:
            raise ValueError(f"Workflow '{name}': condition trigger requires 'all' or 'any'.")
        if trig_type == "sequence" and not seq_steps:
            raise ValueError(f"Workflow '{name}': sequence trigger requires 'steps'.")

        trigger = WorkflowTriggerConfig(
            type=trig_type,
            every_sec=float(trig_raw["every_sec"]) if trig_raw.get("every_sec") is not None else None,
            at_time=str(trig_raw["at_time"]) if trig_raw.get("at_time") is not None else None,
            run_on_start=bool(trig_raw.get("run_on_start", False)),
            all_conditions=all_conds,
            any_conditions=any_conds,
            hold_sec=float(trig_raw.get("hold_sec", 0.0)),
            steps=seq_steps,
            timeout_sec=float(trig_raw.get("timeout_sec", 15.0)),
        )

        actions: list[WorkflowActionConfig] = []
        for s_idx, act in enumerate(wf.get("actions") or []):
            act_type = act.get("type")
            if act_type not in ("click", "input_text", "wait", "wait_for"):
                raise ValueError(
                    f"Workflow '{name}' action[{s_idx}]: type must be 'click', 'input_text', 'wait', or 'wait_for'."
                )
            ctx = f"Workflow '{name}' action[{s_idx}]"
            point_raw = act.get("point")
            point = (int(point_raw[0]), int(point_raw[1])) if point_raw is not None else None
            match_type = act.get("match_type")
            if match_type is not None and match_type not in ("template", "ocr"):
                raise ValueError(f"{ctx}: match_type must be 'template' or 'ocr'.")

            tpl = _resolve_template(act.get("template"), base_dir, ctx) if match_type == "template" else None
            text_q = act.get("text")
            if match_type == "ocr" and not text_q:
                raise ValueError(f"{ctx}: 'text' is required for match_type='ocr'.")

            input_val = act.get("input_value")
            if input_val is None and act_type == "input_text" and match_type != "ocr":
                input_val = act.get("text", "")

            button = act.get("button", "left")
            if button not in ("left", "right", "double"):
                raise ValueError(f"{ctx}: button must be 'left', 'right', or 'double'.")

            actions.append(
                WorkflowActionConfig(
                    type=act_type,
                    point=point,
                    match_type=match_type,
                    template=tpl,
                    confidence=float(act.get("confidence", 0.5 if match_type == "ocr" else 0.85)),
                    grayscale=bool(act.get("grayscale", False)),
                    text=str(text_q) if text_q is not None else None,
                    regex=bool(act.get("regex", False)),
                    case_sensitive=bool(act.get("case_sensitive", False)),
                    offset=_parse_offset(act.get("offset"), ctx),
                    region=_parse_region(act.get("region"), ctx),
                    button=button,
                    input_value=str(input_val or ""),
                    clear_first=bool(act.get("clear_first", True)),
                    press_enter=bool(act.get("press_enter", False)),
                    seconds=float(act.get("seconds", 0.0)),
                    present=bool(act.get("present", True)),
                    wait_timeout_sec=float(act.get("wait_timeout_sec", act.get("timeout_sec", 0.0))),
                    optional=bool(act.get("optional", False)),
                )
            )

        workflows.append(
            WorkflowConfig(
                name=name,
                trigger=trigger,
                actions=actions,
                enabled=bool(wf.get("enabled", True)),
                priority=int(wf.get("priority", 60)),
                cooldown_sec=float(wf.get("cooldown_sec", 1.0)),
                run_once=bool(wf.get("run_once", False)),
            )
        )
    return workflows


def load_config(path: str | Path) -> AppConfig:
    """Load and validate configuration from a YAML file."""
    config_path = Path(path).resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    base_dir = config_path.parent

    win_raw = raw.get("window") or {}
    window = WindowConfig(
        title=win_raw.get("title"),
        title_regex=win_raw.get("title_regex"),
        process_name=win_raw.get("process_name"),
        hwnd=int(win_raw["hwnd"]) if win_raw.get("hwnd") else None,
        restore_if_minimized=bool(win_raw.get("restore_if_minimized", True)),
    )
    if not any([window.title, window.title_regex, window.process_name, window.hwnd]):
        raise ValueError(
            "window config must specify at least one of: title, title_regex, process_name, or hwnd."
        )

    scan_raw = raw.get("scanner") or {}
    input_mode = str(scan_raw.get("input_mode", "post_message"))
    if input_mode not in ("post_message", "send_input"):
        raise ValueError("scanner.input_mode must be 'post_message' or 'send_input'.")

    scanner = ScannerConfig(
        interval_sec=float(scan_raw.get("interval_sec", 0.5)),
        pause_hotkey=str(scan_raw.get("pause_hotkey", "F8")).upper(),
        stop_hotkey=str(scan_raw.get("stop_hotkey", "F9")).upper(),
        debug_dir=str(scan_raw.get("debug_dir", "debug_frames")),
        input_mode=input_mode,  # type: ignore[arg-type]
        activate_window=bool(scan_raw.get("activate_window", True)),
        restore_cursor=bool(scan_raw.get("restore_cursor", True)),
        restore_focus=bool(scan_raw.get("restore_focus", True)),
        delay_sec=float(scan_raw.get("delay_sec", 0.0)),
        act_on_all=bool(scan_raw.get("act_on_all", False)),
    )

    rules: list[RuleConfig] = []
    for idx, item in enumerate(raw.get("rules") or []):
        name = str(item.get("name") or f"rule_{idx}")
        match_type = item.get("match_type")
        if match_type not in ("template", "ocr"):
            raise ValueError(f"Rule '{name}': match_type must be 'template' or 'ocr'.")

        action = item.get("action")
        if action not in ("click", "input_text", "ignore", "blocker"):
            raise ValueError(
                f"Rule '{name}': action must be 'click', 'input_text', 'ignore', or 'blocker'."
            )

        template_path = item.get("template")
        if match_type == "template":
            if not template_path:
                raise ValueError(f"Rule '{name}': template path is required for match_type='template'.")
            resolved_tpl = Path(template_path)
            if not resolved_tpl.is_absolute():
                resolved_tpl = (base_dir / resolved_tpl).resolve()
            template_path = str(resolved_tpl)

        # For input_text rules, allow 'input_value' or 'text' (when match_type is template)
        input_value = item.get("input_value")
        if input_value is None and action == "input_text" and match_type == "template":
            input_value = item.get("text", "")

        text_query = item.get("text")
        if match_type == "ocr" and not text_query:
            raise ValueError(f"Rule '{name}': 'text' is required for match_type='ocr'.")

        button = item.get("button", "left")
        if button not in ("left", "right", "double"):
            raise ValueError(f"Rule '{name}': button must be 'left', 'right', or 'double'.")

        rules.append(
            RuleConfig(
                name=name,
                match_type=match_type,
                action=action,
                priority=int(item.get("priority", 0)),
                cooldown_sec=float(item.get("cooldown_sec", 1.0)),
                delay_sec=float(item["delay_sec"]) if item.get("delay_sec") is not None else None,
                match_all=bool(item.get("match_all", False)),
                template=template_path,
                confidence=float(item.get("confidence", 0.5 if match_type == "ocr" else 0.85)),
                grayscale=bool(item.get("grayscale", False)),
                text=str(text_query) if text_query is not None else None,
                regex=bool(item.get("regex", False)),
                case_sensitive=bool(item.get("case_sensitive", False)),
                button=button,
                offset=_parse_offset(item.get("offset"), name),
                input_value=str(input_value or ""),
                clear_first=bool(item.get("clear_first", True)),
                press_enter=bool(item.get("press_enter", False)),
                region=_parse_region(item.get("region"), name),
            )
        )

    workflows = _parse_workflows(raw.get("workflows") or [], base_dir)
    return AppConfig(
        window=window,
        scanner=scanner,
        rules=rules,
        workflows=workflows,
        base_dir=base_dir,
    )
