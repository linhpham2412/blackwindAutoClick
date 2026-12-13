# Blackwind AutoClick

A Windows background visual autoclicker built with Python, OpenCV, RapidOCR, and Win32 APIs (`PrintWindow` + `PostMessage`).

## Features
- **Open or minimized window targeting**: Finds windows by title, regex, process name, or `HWND`. Restores minimized windows without stealing focus (`SW_SHOWNOACTIVATE`) so frames keep rendering.
- **Background capture & input**: Captures client frames via `PrintWindow` (`PW_RENDERFULLCONTENT`) and sends clicks (`left`, `right`, `double`) and text input (`WM_CHAR` / `WM_KEYDOWN`) via `PostMessage` without taking over your physical mouse or keyboard.
- **Dual recognition**: Image template matching (`OpenCV`) and OCR text recognition (`RapidOCR`).
- **Priority & ignore rules**:
  - `blocker`: skips the scan cycle if a blocking element is visible.
  - `ignore`: prevents clicking/typing on matching elements or overlapping regions.
  - `click` / `input_text`: evaluated in descending `priority` order with per-rule cooldowns.
- **Global hotkeys**: Pause/Resume (`F8`) and Stop (`F9`) by default.

## Setup
```powershell
pip install -r requirements.txt
copy config.example.yaml config.yaml
```

## Usage
1. **List open/minimized windows**:
   ```powershell
   python -m blackwind list-windows
   ```
2. **Crop template PNGs from a window**:
   ```powershell
   python -m blackwind crop --window "Your Window Title"
   ```
3. **Test OCR on a window**:
   ```powershell
   python -m blackwind test-ocr --window "Your Window Title"
   ```
4. **Run the autoclicker**:
   ```powershell
   python -m blackwind run --config config.yaml
   ```
   Add `--debug` to save annotated scan frames to `debug_frames/latest_scan.png`, or `--once` for a single cycle.
