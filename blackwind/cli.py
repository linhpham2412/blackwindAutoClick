"""Command-line interface for Blackwind AutoClick."""

from __future__ import annotations

import argparse
import logging
import sys

from blackwind.config import WindowConfig, load_config
from blackwind.engine import AutoClickEngine
from blackwind.recognizer import ElementRecognizer
from blackwind.win32_window import (
    capture_client_frame,
    enable_dpi_awareness,
    ensure_capturable,
    find_window,
    list_windows,
)


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


def _cmd_list_windows() -> int:
    windows = list_windows()
    if not windows:
        print("No visible windows found.")
        return 0
    print(f"{'HWND':<10} {'MIN':<5} {'SIZE':<12} {'PROCESS':<22} TITLE")
    print("-" * 80)
    for w in windows:
        size_str = f"{w.width}x{w.height}"
        min_str = "yes" if w.is_minimized else "no"
        print(f"{w.hwnd:<10} {min_str:<5} {size_str:<12} {w.process_name[:21]:<22} {w.title}")
    return 0


def _cmd_run(config_path: str, debug: bool, once: bool) -> int:
    cfg = load_config(config_path)
    engine = AutoClickEngine(cfg, debug=debug)
    if once:
        win = find_window(cfg.window)
        if win is None:
            print("Target window not found.", file=sys.stderr)
            return 1
        engine.run_once(win.hwnd)
        return 0
    engine.run()
    return 0


def _cmd_crop(window_title: str | None, image_path: str | None, output_dir: str) -> int:
    from blackwind.cropper import launch_cropper

    launch_cropper(window_title=window_title, image_path=image_path, output_dir=output_dir)
    return 0


def _cmd_test_ocr(window_title: str) -> int:
    win = find_window(WindowConfig(title=window_title))
    if win is None:
        print(f"Window matching '{window_title}' not found.", file=sys.stderr)
        return 1
    ensure_capturable(win.hwnd, restore_if_minimized=True)
    frame = capture_client_frame(win.hwnd)
    if frame is None:
        print("Failed to capture frame.", file=sys.stderr)
        return 1
    rec = ElementRecognizer()
    entries = rec.run_ocr(frame, region=None)
    if not entries:
        print("No text detected.")
        return 0
    print(f"Detected {len(entries)} text elements in '{win.title}':")
    for x, y, w, h, text, score in entries:
        print(f"  [{x:>4}, {y:>4}, {w:>4}x{h:<4}] conf={score:.2f} | {text}")
    return 0


def main(argv: list[str] | None = None) -> int:
    enable_dpi_awareness()

    parser = argparse.ArgumentParser(
        prog="blackwind",
        description="Windows background visual autoclicker (OpenCV + RapidOCR + Win32 PostMessage).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-windows", help="List open and minimized Windows windows.")

    run_p = sub.add_parser("run", help="Run the autoclicker with a YAML config.")
    run_p.add_argument("-c", "--config", default="config.yaml", help="Path to YAML config file.")
    run_p.add_argument("--debug", action="store_true", help="Save annotated debug frames.")
    run_p.add_argument("--once", action="store_true", help="Run a single scan cycle and exit.")

    crop_p = sub.add_parser("crop", help="Capture a window (or open an image) and crop template PNGs.")
    crop_src = crop_p.add_mutually_exclusive_group(required=True)
    crop_src.add_argument("-w", "--window", help="Window title substring.")
    crop_src.add_argument("-i", "--image", help="Existing PNG/image file to zoom and re-crop.")
    crop_p.add_argument("-o", "--output", default="templates", help="Output directory for PNGs.")

    ocr_p = sub.add_parser("test-ocr", help="Capture a window and print all OCR-detected text.")
    ocr_p.add_argument("-w", "--window", required=True, help="Window title substring.")

    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if args.command == "list-windows":
        return _cmd_list_windows()
    if args.command == "run":
        return _cmd_run(args.config, debug=args.debug, once=args.once)
    if args.command == "crop":
        return _cmd_crop(args.window, image_path=args.image, output_dir=args.output)
    if args.command == "test-ocr":
        return _cmd_test_ocr(args.window)
    return 1
