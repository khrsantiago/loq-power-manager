"""Native Cairo power & battery history chart for GTK 4 / Libadwaita."""

import datetime
import math
from typing import Dict, List

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk


class PowerChart(Gtk.DrawingArea):
    """Draws Watts (filled area + line) and battery % (dashed line) over time."""

    def __init__(self) -> None:
        super().__init__()
        self._series: List[Dict[str, object]] = []
        self.set_content_height(210)
        self.set_hexpand(True)
        self.set_draw_func(self._on_draw)

    def set_series(self, series: List[Dict[str, object]]) -> None:
        self._series = series or []
        self.queue_draw()

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        dark = Adw.StyleManager.get_default().get_dark()
        if dark:
            bg_color = (0.14, 0.14, 0.15, 1.0)
            grid_color = (1.0, 1.0, 1.0, 0.08)
            text_color = (0.85, 0.85, 0.88, 0.85)
            muted_color = (0.75, 0.75, 0.78, 0.65)
            bat_pct_color = (0.38, 0.68, 0.98, 0.75)
        else:
            bg_color = (0.98, 0.98, 0.99, 1.0)
            grid_color = (0.0, 0.0, 0.0, 0.08)
            text_color = (0.15, 0.15, 0.18, 0.90)
            muted_color = (0.35, 0.35, 0.40, 0.70)
            bat_pct_color = (0.12, 0.45, 0.88, 0.75)

        # Rounded background
        r = 10.0
        cr.new_sub_path()
        cr.arc(width - r, r, r, -math.pi / 2, 0)
        cr.arc(width - r, height - r, r, 0, math.pi / 2)
        cr.arc(r, height - r, r, math.pi / 2, math.pi)
        cr.arc(r, r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()
        cr.set_source_rgba(*bg_color)
        cr.fill_preserve()
        cr.set_source_rgba(*grid_color)
        cr.set_line_width(1.0)
        cr.stroke()

        points = [p for p in self._series if p.get("ts") is not None]
        if len(points) < 2:
            cr.set_source_rgba(*muted_color)
            cr.select_font_face("Sans", 0, 0)
            cr.set_font_size(13)
            msg = "Not enough samples yet — the monitor records every 60 s"
            ext = cr.text_extents(msg)
            cr.move_to((width - ext.width) / 2.0, (height + ext.height) / 2.0)
            cr.show_text(msg)
            return

        pad_left = 48.0
        pad_right = 42.0
        pad_top = 24.0
        pad_bottom = 28.0
        plot_w = max(10.0, width - pad_left - pad_right)
        plot_h = max(10.0, height - pad_top - pad_bottom)

        ts_vals = [float(p["ts"]) for p in points]
        ts_min, ts_max = ts_vals[0], ts_vals[-1]
        ts_span = max(1.0, ts_max - ts_min)

        watts_vals = [float(p["bat_watts"]) for p in points if p.get("bat_watts") is not None]
        max_w = max(watts_vals) if watts_vals else 20.0
        w_ceil = max(15.0, math.ceil((max_w * 1.15) / 5.0) * 5.0)

        def x_of(ts: float) -> float:
            return pad_left + ((ts - ts_min) / ts_span) * plot_w

        def y_watts(w: float) -> float:
            return pad_top + plot_h - (max(0.0, min(w_ceil, w)) / w_ceil) * plot_h

        def y_pct(pct: float) -> float:
            return pad_top + plot_h - (max(0.0, min(100.0, pct)) / 100.0) * plot_h

        # Horizontal gridlines & labels
        cr.select_font_face("Sans", 0, 0)
        cr.set_font_size(10)
        steps = 4
        for i in range(steps + 1):
            frac = i / steps
            y = pad_top + plot_h - frac * plot_h
            cr.set_source_rgba(*grid_color)
            cr.set_line_width(1.0)
            cr.move_to(pad_left, y)
            cr.line_to(pad_left + plot_w, y)
            cr.stroke()

            w_label = f"{w_ceil * frac:.0f}W"
            cr.set_source_rgba(*muted_color)
            ext = cr.text_extents(w_label)
            cr.move_to(pad_left - ext.width - 6, y + ext.height / 2.0 - 1)
            cr.show_text(w_label)

            pct_label = f"{100 * frac:.0f}%"
            cr.move_to(pad_left + plot_w + 6, y + ext.height / 2.0 - 1)
            cr.show_text(pct_label)

        # Time axis labels (start, mid, end)
        for frac in (0.0, 0.5, 1.0):
            ts_lbl = ts_min + frac * ts_span
            dt = datetime.datetime.fromtimestamp(ts_lbl)
            fmt = "%d/%m %H:%M" if ts_span > 36 * 3600 else "%H:%M"
            lbl = dt.strftime(fmt)
            ext = cr.text_extents(lbl)
            x = pad_left + frac * plot_w - ext.width * frac
            cr.set_source_rgba(*muted_color)
            cr.move_to(x, height - 9)
            cr.show_text(lbl)

        # Legend at top
        cr.set_font_size(10.5)
        cr.set_source_rgba(0.95, 0.55, 0.16, 0.95)
        cr.rectangle(pad_left, 7, 10, 6)
        cr.fill()
        cr.set_source_rgba(*text_color)
        cr.move_to(pad_left + 14, 13.5)
        cr.show_text("Battery Draw (W)")

        cr.set_source_rgba(0.22, 0.72, 0.42, 0.95)
        cr.rectangle(pad_left + 125, 7, 10, 6)
        cr.fill()
        cr.set_source_rgba(*text_color)
        cr.move_to(pad_left + 139, 13.5)
        cr.show_text("AC (W)")

        cr.set_source_rgba(*bat_pct_color)
        cr.rectangle(pad_left + 195, 7, 10, 6)
        cr.fill()
        cr.set_source_rgba(*text_color)
        cr.move_to(pad_left + 209, 13.5)
        cr.show_text("Battery (%)")

        # Draw Watts line + soft area fill
        w_pts = [p for p in points if p.get("bat_watts") is not None]
        if len(w_pts) >= 2:
            cr.save()
            # Filled area (amber tint)
            cr.move_to(x_of(float(w_pts[0]["ts"])), pad_top + plot_h)
            for p in w_pts:
                cr.line_to(x_of(float(p["ts"])), y_watts(float(p["bat_watts"])))
            cr.line_to(x_of(float(w_pts[-1]["ts"])), pad_top + plot_h)
            cr.close_path()
            cr.set_source_rgba(0.95, 0.55, 0.16, 0.16)
            cr.fill()

            # Colored segments (amber on battery, green on AC)
            cr.set_line_width(2.0)
            for i in range(1, len(w_pts)):
                p0, p1 = w_pts[i - 1], w_pts[i]
                if p1.get("ac_online"):
                    cr.set_source_rgba(0.22, 0.72, 0.42, 0.95)
                else:
                    cr.set_source_rgba(0.95, 0.55, 0.16, 0.95)
                cr.move_to(x_of(float(p0["ts"])), y_watts(float(p0["bat_watts"])))
                cr.line_to(x_of(float(p1["ts"])), y_watts(float(p1["bat_watts"])))
                cr.stroke()
            cr.restore()

        # Draw battery % dashed line
        pct_pts = [p for p in points if p.get("bat_pct") is not None]
        if len(pct_pts) >= 2:
            cr.save()
            cr.set_source_rgba(*bat_pct_color)
            cr.set_line_width(1.6)
            cr.set_dash([5.0, 4.0])
            cr.move_to(x_of(float(pct_pts[0]["ts"])), y_pct(float(pct_pts[0]["bat_pct"])))
            for p in pct_pts[1:]:
                cr.line_to(x_of(float(p["ts"])), y_pct(float(p["bat_pct"])))
            cr.stroke()
            cr.restore()
