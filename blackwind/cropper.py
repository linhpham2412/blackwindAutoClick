"""Interactive Tkinter helper to capture a window (or load an image), zoom/pan, and crop templates."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import cv2
import numpy as np
from PIL import Image, ImageTk

from blackwind.config import WindowConfig
from blackwind.win32_window import capture_client_frame, ensure_capturable, find_window


def launch_cropper(
    window_title: str | None = None,
    image_path: str | None = None,
    output_dir: str = "templates",
) -> None:
    """Capture a frame from the target window (or load an image) and open an interactive crop UI."""
    if image_path:
        src_path = Path(image_path)
        if not src_path.exists():
            raise FileNotFoundError(f"Image file not found: {src_path}")
        frame_bgr = cv2.imread(str(src_path), cv2.IMREAD_COLOR)
        if frame_bgr is None:
            raise ValueError(f"Failed to read image file: {src_path}")
        title_label = src_path.name
    elif window_title:
        win = find_window(WindowConfig(title=window_title))
        if win is None:
            raise RuntimeError(f"Window matching '{window_title}' not found.")
        ensure_capturable(win.hwnd, restore_if_minimized=True)
        frame_bgr = capture_client_frame(win.hwnd)
        if frame_bgr is None:
            raise RuntimeError(f"Could not capture frame from '{win.title}'.")
        title_label = win.title
    else:
        raise ValueError("Either window_title or image_path must be provided.")

    out_path_dir = Path(output_dir)
    out_path_dir.mkdir(parents=True, exist_ok=True)

    root = tk.Tk()
    root.title(f"Blackwind Cropper — {title_label}")

    max_w = min(1400, root.winfo_screenwidth() - 100)
    max_h = min(820, root.winfo_screenheight() - 160)

    # History stack of (bgr_image, origin_x, origin_y) so user can crop into selection & undo
    history: list[tuple[np.ndarray, int, int]] = [(frame_bgr, 0, 0)]

    state: dict[str, object] = {
        "scale": 1.0,
        "tk_img": None,
        "img_item": None,
        "rect_item": None,
        "drag_start": None,  # (canvas_x, canvas_y)
        "selection": None,   # (x1, y1, x2, y2) in current image pixel coords
    }

    # --- Top Toolbar ---
    toolbar = tk.Frame(root, padx=6, pady=4)
    toolbar.pack(fill="x")

    zoom_label_var = tk.StringVar(value="100%")
    info_var = tk.StringVar(
        value="Drag to select. MouseWheel/+/- to zoom. 'Crop Into Selection' to refine, 'Save PNG' to export."
    )

    def current_img() -> tuple[np.ndarray, int, int]:
        return history[-1]

    def fit_scale_for(img: np.ndarray) -> float:
        h, w = img.shape[:2]
        return min(1.0, max_w / max(1, w), max_h / max(1, h))

    def render_canvas() -> None:
        img_bgr, _, _ = current_img()
        h, w = img_bgr.shape[:2]
        scale = float(state["scale"])
        disp_w = max(1, int(round(w * scale)))
        disp_h = max(1, int(round(h * scale)))

        rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb)
        if scale != 1.0:
            resample = Image.Resampling.NEAREST if scale > 1.0 else Image.Resampling.LANCZOS
            pil_img = pil_img.resize((disp_w, disp_h), resample)

        tk_img = ImageTk.PhotoImage(pil_img)
        state["tk_img"] = tk_img

        canvas.delete("all")
        state["img_item"] = canvas.create_image(0, 0, anchor="nw", image=tk_img)
        canvas.config(scrollregion=(0, 0, disp_w, disp_h))
        state["rect_item"] = None

        sel = state["selection"]
        if sel is not None:
            sx1, sy1, sx2, sy2 = sel  # type: ignore[misc]
            state["rect_item"] = canvas.create_rectangle(
                sx1 * scale,
                sy1 * scale,
                sx2 * scale,
                sy2 * scale,
                outline="#00ff00",
                width=2,
            )

        zoom_label_var.set(f"{int(round(scale * 100))}% ({w}x{h})")
        undo_btn.config(state="normal" if len(history) > 1 else "disabled")

    def set_zoom(new_scale: float) -> None:
        clamped = max(0.2, min(12.0, new_scale))
        state["scale"] = clamped
        render_canvas()

    def zoom_in(_: object = None) -> None:
        set_zoom(float(state["scale"]) * 1.25)

    def zoom_out(_: object = None) -> None:
        set_zoom(float(state["scale"]) / 1.25)

    def zoom_reset(_: object = None) -> None:
        img_bgr, _, _ = current_img()
        state["scale"] = fit_scale_for(img_bgr)
        render_canvas()

    def crop_into_selection() -> None:
        sel = state["selection"]
        if sel is None:
            messagebox.showinfo("No Selection", "Drag a box on the image first to crop into it.")
            return
        x1, y1, x2, y2 = sel  # type: ignore[misc]
        if (x2 - x1) < 4 or (y2 - y1) < 4:
            messagebox.showwarning("Selection Too Small", "Please select at least a 4x4 region.")
            return

        img_bgr, base_x, base_y = current_img()
        sub = img_bgr[y1:y2, x1:x2].copy()
        history.append((sub, base_x + x1, base_y + y1))
        state["selection"] = None
        state["scale"] = min(4.0, max(1.0, fit_scale_for(sub)))
        render_canvas()
        info_var.set(
            f"Cropped to {sub.shape[1]}x{sub.shape[0]} (window offset [{base_x + x1}, {base_y + y1}]). "
            "Select again to refine or click 'Save PNG'."
        )

    def undo_crop() -> None:
        if len(history) <= 1:
            return
        history.pop()
        state["selection"] = None
        img_bgr, _, _ = current_img()
        state["scale"] = fit_scale_for(img_bgr)
        render_canvas()
        info_var.set("Reverted to previous image.")

    def save_selection() -> None:
        img_bgr, base_x, base_y = current_img()
        sel = state["selection"]
        if sel is not None:
            x1, y1, x2, y2 = sel  # type: ignore[misc]
            if (x2 - x1) < 2 or (y2 - y1) < 2:
                messagebox.showwarning("Selection Too Small", "Selection must be at least 2x2 pixels.")
                return
            crop_img = img_bgr[y1:y2, x1:x2]
            abs_x, abs_y = base_x + x1, base_y + y1
            w, h = x2 - x1, y2 - y1
        else:
            # Save the current cropped image itself if no sub-box is drawn
            crop_img = img_bgr
            abs_x, abs_y = base_x, base_y
            h, w = crop_img.shape[:2]

        save_file = filedialog.asksaveasfilename(
            parent=root,
            initialdir=str(out_path_dir.resolve()),
            defaultextension=".png",
            filetypes=[("PNG Image", "*.png")],
            title="Save Template Image",
        )
        if not save_file:
            return

        cv2.imwrite(save_file, crop_img)
        rel_or_abs = save_file
        try:
            rel_or_abs = str(Path(save_file).resolve().relative_to(Path.cwd().resolve())).replace("\\", "/")
        except ValueError:
            pass

        snippet = (
            f'  - name: "{Path(save_file).stem}"\n'
            f'    match_type: "template"\n'
            f'    template: "{rel_or_abs}"\n'
            f"    confidence: 0.85\n"
            f'    action: "click"\n'
            f"    priority: 50\n"
            f"    # Optional region: [{max(0, abs_x - 20)}, {max(0, abs_y - 20)}, {w + 40}, {h + 40}]"
        )
        print("\n--- Suggested YAML Rule ---")
        print(snippet)
        print("---------------------------\n")
        info_var.set(f"Saved {rel_or_abs} ({w}x{h} at [{abs_x}, {abs_y}]). YAML snippet printed to console.")
        messagebox.showinfo("Saved", f"Template saved to:\n{save_file}\n\nYAML snippet printed to console.")

    tk.Button(toolbar, text="Zoom -", command=zoom_out).pack(side="left", padx=2)
    tk.Button(toolbar, text="Zoom +", command=zoom_in).pack(side="left", padx=2)
    tk.Button(toolbar, text="Fit / Reset", command=zoom_reset).pack(side="left", padx=2)
    tk.Label(toolbar, textvariable=zoom_label_var, width=18, anchor="w").pack(side="left", padx=6)

    tk.Button(toolbar, text="Crop Into Selection", command=crop_into_selection, bg="#d9f2d9").pack(
        side="left", padx=4
    )
    undo_btn = tk.Button(toolbar, text="Back / Undo Crop", command=undo_crop, state="disabled")
    undo_btn.pack(side="left", padx=2)
    tk.Button(toolbar, text="Save PNG...", command=save_selection, bg="#d9e8ff").pack(side="right", padx=4)

    tk.Label(root, textvariable=info_var, anchor="w", padx=8, pady=2).pack(fill="x")

    # --- Scrollable Canvas ---
    frame_wrap = tk.Frame(root)
    frame_wrap.pack(fill="both", expand=True)

    h_scroll = tk.Scrollbar(frame_wrap, orient="horizontal")
    v_scroll = tk.Scrollbar(frame_wrap, orient="vertical")

    init_scale = fit_scale_for(frame_bgr)
    state["scale"] = init_scale
    init_w = min(max_w, max(320, int(frame_bgr.shape[1] * init_scale)))
    init_h = min(max_h, max(240, int(frame_bgr.shape[0] * init_scale)))

    canvas = tk.Canvas(
        frame_wrap,
        width=init_w,
        height=init_h,
        cursor="crosshair",
        xscrollcommand=h_scroll.set,
        yscrollcommand=v_scroll.set,
        bg="#222222",
    )
    h_scroll.config(command=canvas.xview)
    v_scroll.config(command=canvas.yview)

    v_scroll.pack(side="right", fill="y")
    h_scroll.pack(side="bottom", fill="x")
    canvas.pack(side="left", fill="both", expand=True)

    def _canvas_to_img_coords(cx: float, cy: float) -> tuple[int, int]:
        img_bgr, _, _ = current_img()
        h, w = img_bgr.shape[:2]
        scale = float(state["scale"])
        ix = max(0, min(w, int(round(cx / scale))))
        iy = max(0, min(h, int(round(cy / scale))))
        return ix, iy

    def on_press(event: tk.Event) -> None:
        cx = canvas.canvasx(event.x)
        cy = canvas.canvasy(event.y)
        state["drag_start"] = (cx, cy)
        if state["rect_item"] is not None:
            canvas.delete(state["rect_item"])
            state["rect_item"] = None

    def on_drag(event: tk.Event) -> None:
        start = state["drag_start"]
        if start is None:
            return
        cx = canvas.canvasx(event.x)
        cy = canvas.canvasy(event.y)
        if state["rect_item"] is not None:
            canvas.delete(state["rect_item"])
        state["rect_item"] = canvas.create_rectangle(
            start[0], start[1], cx, cy, outline="#00ff00", width=2
        )

    def on_release(event: tk.Event) -> None:
        start = state["drag_start"]
        if start is None:
            return
        state["drag_start"] = None
        cx = canvas.canvasx(event.x)
        cy = canvas.canvasy(event.y)
        x1, y1 = _canvas_to_img_coords(min(start[0], cx), min(start[1], cy))
        x2, y2 = _canvas_to_img_coords(max(start[0], cx), max(start[1], cy))
        if (x2 - x1) < 2 or (y2 - y1) < 2:
            state["selection"] = None
            return
        state["selection"] = (x1, y1, x2, y2)
        info_var.set(
            f"Selected {x2 - x1}x{y2 - y1} at [{x1}, {y1}]. Click 'Crop Into Selection' to refine or 'Save PNG...'."
        )

    def on_right_click(_: tk.Event) -> None:
        state["selection"] = None
        if state["rect_item"] is not None:
            canvas.delete(state["rect_item"])
            state["rect_item"] = None

    def on_mousewheel(event: tk.Event) -> None:
        if event.delta > 0:
            zoom_in()
        elif event.delta < 0:
            zoom_out()

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<Button-3>", on_right_click)
    canvas.bind("<MouseWheel>", on_mousewheel)

    root.bind("<plus>", zoom_in)
    root.bind("<equal>", zoom_in)
    root.bind("<minus>", zoom_out)
    root.bind("0", zoom_reset)

    render_canvas()
    root.mainloop()
