#!/usr/bin/env python3
"""ViaUnix - Biblioteca visual compartilhada (GTK3 + RGBA + Cairo) para avisos na estacao."""

from __future__ import annotations

import math
import os
from typing import Callable, Optional

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

try:
    import cairo  # type: ignore
except Exception:
    cairo = None


LOGO_PATHS = (
    "/usr/share/pixmaps/viaunix-gdm-logo.png",
    "/usr/share/pixmaps/viaunix-logo.png",
)

BASE_CSS = b"""
window.vx-transparent {
    background-color: transparent;
}
window.vx-opaque {
    background-color: #0b1426;
}

.vx-card {
    background-image: linear-gradient(180deg, #101d35 0%, #0a1324 100%);
    border: 1px solid rgba(148, 184, 232, 0.20);
    border-radius: 18px;
    box-shadow: 0 18px 40px rgba(0, 0, 0, 0.58), 0 4px 12px rgba(0, 0, 0, 0.35);
    margin: 22px;
}
window.vx-opaque .vx-card {
    margin: 0;
    border-radius: 0;
    box-shadow: none;
}

.vx-accent-bar {
    min-height: 4px;
    border-top-left-radius: 17px;
    border-top-right-radius: 17px;
}
window.vx-opaque .vx-accent-bar {
    border-radius: 0;
}
.vx-accent-sky {
    background-image: linear-gradient(90deg, #0ea5e9 0%, #38bdf8 60%, #7dd3fc 100%);
}
.vx-accent-amber {
    background-image: linear-gradient(90deg, #d97706 0%, #f59e0b 55%, #fbbf24 100%);
}
.vx-accent-rose {
    background-image: linear-gradient(90deg, #dc2626 0%, #f43f5e 60%, #fb7185 100%);
}
.vx-accent-emerald {
    background-image: linear-gradient(90deg, #059669 0%, #10b981 60%, #34d399 100%);
}

.vx-card-body {
    padding: 18px 24px 22px 24px;
}

.vx-brand-pill {
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1.1px;
    color: #93c5fd;
    background-color: rgba(56, 189, 248, 0.10);
    border: 1px solid rgba(56, 189, 248, 0.22);
    border-radius: 999px;
    padding: 3px 10px;
}

button.vx-close {
    background-image: none;
    background-color: rgba(148, 163, 184, 0.08);
    color: #94a3b8;
    border: 1px solid rgba(148, 163, 184, 0.14);
    border-radius: 999px;
    min-width: 28px;
    min-height: 28px;
    padding: 0;
    font-size: 14px;
    font-weight: 600;
    transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease;
}
button.vx-close:hover {
    background-color: rgba(244, 63, 94, 0.18);
    border-color: rgba(244, 63, 94, 0.40);
    color: #fda4af;
}
button.vx-close:active {
    background-color: rgba(244, 63, 94, 0.30);
}

label.vx-title {
    color: #f8fafc;
    font-size: 17px;
    font-weight: 700;
}
label.vx-subtitle {
    color: #94a3b8;
    font-size: 12.5px;
}

.vx-details {
    background-color: rgba(5, 11, 23, 0.72);
    border: 1px solid rgba(148, 184, 232, 0.13);
    border-radius: 12px;
    padding: 12px 15px;
}
.vx-divider {
    background-color: rgba(148, 184, 232, 0.10);
    min-height: 1px;
}
label.vx-field-k {
    color: #64748b;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.9px;
}
label.vx-field-v {
    color: #e2e8f0;
    font-size: 13px;
    font-weight: 600;
}
label.vx-operator-chip {
    color: #fde68a;
    background-color: rgba(245, 158, 11, 0.13);
    border: 1px solid rgba(245, 158, 11, 0.28);
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 12.5px;
    font-weight: 700;
}

label.vx-timer-hint {
    color: #94a3b8;
    font-size: 12px;
}
label.vx-timer-pill {
    color: #e2e8f0;
    background-color: rgba(148, 163, 184, 0.14);
    border: 1px solid rgba(148, 163, 184, 0.24);
    border-radius: 999px;
    padding: 2px 9px;
    font-family: monospace;
    font-size: 12px;
    font-weight: 700;
}
label.vx-timer-pill.vx-urgent {
    color: #fecdd3;
    background-color: rgba(244, 63, 94, 0.20);
    border-color: rgba(244, 63, 94, 0.45);
}

progressbar.vx-progress trough {
    background-color: rgba(15, 23, 42, 0.90);
    border: 1px solid rgba(148, 184, 232, 0.12);
    border-radius: 999px;
    min-height: 7px;
}
progressbar.vx-progress progress {
    border-radius: 999px;
    min-height: 7px;
}
progressbar.vx-progress-sky progress {
    background-image: linear-gradient(90deg, #0284c7, #38bdf8);
}
progressbar.vx-progress-amber progress {
    background-image: linear-gradient(90deg, #d97706, #fbbf24);
}
progressbar.vx-progress-rose progress {
    background-image: linear-gradient(90deg, #e11d48, #fb7185);
}
progressbar.vx-progress-emerald progress {
    background-image: linear-gradient(90deg, #059669, #34d399);
}

button.vx-btn-deny {
    background-image: none;
    background-color: rgba(244, 63, 94, 0.12);
    color: #fda4af;
    border: 1px solid rgba(244, 63, 94, 0.34);
    border-radius: 11px;
    padding: 10px 16px;
    min-height: 22px;
    font-size: 13px;
    font-weight: 700;
    transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}
button.vx-btn-deny:hover {
    background-color: rgba(244, 63, 94, 0.24);
    border-color: rgba(244, 63, 94, 0.60);
    color: #fff1f2;
}
button.vx-btn-deny:active {
    background-color: rgba(225, 29, 72, 0.36);
}

button.vx-btn-allow {
    background-image: linear-gradient(135deg, #10b981 0%, #059669 100%);
    color: #ffffff;
    border: 1px solid rgba(52, 211, 153, 0.45);
    border-radius: 11px;
    padding: 10px 18px;
    min-height: 22px;
    font-size: 13px;
    font-weight: 700;
    box-shadow: 0 4px 14px rgba(16, 185, 129, 0.28);
    transition: background-image 140ms ease, box-shadow 140ms ease;
}
button.vx-btn-allow:hover {
    background-image: linear-gradient(135deg, #34d399 0%, #10b981 100%);
    box-shadow: 0 6px 18px rgba(16, 185, 129, 0.40);
}
button.vx-btn-allow:active {
    background-image: linear-gradient(135deg, #059669 0%, #047857 100%);
}

/* Barra flutuante (pilula) de Acesso Remoto Ativo */
.vx-pill {
    background-image: linear-gradient(180deg, rgba(16, 29, 53, 0.96) 0%, rgba(9, 17, 32, 0.96) 100%);
    border: 1px solid rgba(148, 184, 232, 0.26);
    border-radius: 999px;
    box-shadow: 0 12px 28px rgba(0, 0, 0, 0.52), 0 0 0 1px rgba(255, 159, 26, 0.14);
    padding: 7px 10px 7px 14px;
    margin: 10px 16px 16px 16px;
}
window.vx-opaque .vx-pill {
    margin: 0;
    border-radius: 10px;
    box-shadow: none;
}
label.vx-pill-title {
    color: #f1f5f9;
    font-size: 12.5px;
    font-weight: 700;
}
label.vx-pill-sep {
    color: #475569;
    font-size: 12px;
}
label.vx-pill-op {
    color: #fde68a;
    background-color: rgba(245, 158, 11, 0.14);
    border: 1px solid rgba(245, 158, 11, 0.30);
    border-radius: 999px;
    padding: 2px 9px;
    font-size: 12px;
    font-weight: 700;
}
label.vx-pill-timer {
    color: #cbd5e1;
    background-color: rgba(15, 23, 42, 0.85);
    border: 1px solid rgba(148, 184, 232, 0.16);
    border-radius: 999px;
    padding: 2px 9px;
    font-family: monospace;
    font-size: 11.5px;
    font-weight: 700;
}
button.vx-pill-stop {
    background-image: none;
    background-color: rgba(239, 68, 68, 0.20);
    color: #fecaca;
    border: 1px solid rgba(239, 68, 68, 0.45);
    border-radius: 999px;
    padding: 4px 13px;
    font-size: 12px;
    font-weight: 700;
    transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease;
}
button.vx-pill-stop:hover {
    background-color: #dc2626;
    border-color: #ef4444;
    color: #ffffff;
}
button.vx-pill-stop:active {
    background-color: #b91c1c;
}
"""


def install_css(extra_css: bytes = b"") -> None:
    """Registra o tema CSS moderno ViaUnix na tela GTK atual."""
    provider = Gtk.CssProvider()
    provider.load_from_data(BASE_CSS + extra_css)
    screen = Gdk.Screen.get_default()
    if screen is not None:
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )


def setup_rgba_window(win: Gtk.Window) -> bool:
    """Configura janela sem bordas nativas com suporte a transparencia RGBA real (cantos arredondados + sombra).

    Retorna True se o compositor suporta RGBA, ou False em fallback opaco seguro.
    """
    win.set_decorated(False)
    screen = win.get_screen()
    visual = screen.get_rgba_visual() if screen is not None else None
    composited = bool(screen is not None and visual is not None and screen.is_composited())
    if composited:
        win.set_visual(visual)
        win.set_app_paintable(True)
        win.get_style_context().add_class("vx-transparent")
        if cairo is not None:
            def _on_draw(_w, cr):
                cr.save()
                cr.set_operator(cairo.OPERATOR_SOURCE)
                cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
                cr.paint()
                cr.restore()
                return False

            win.connect("draw", _on_draw)
    else:
        win.get_style_context().add_class("vx-opaque")
    return composited


def make_draggable(win: Gtk.Window, widget: Gtk.Widget) -> None:
    """Permite arrastar uma janela sem decoracao clicando no widget informado."""
    widget.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)

    def _on_press(_w, event):
        if event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            win.begin_move_drag(event.button, int(event.x_root), int(event.y_root), event.time)
            return True
        return False

    widget.connect("button-press-event", _on_press)


def bind_escape(win: Gtk.Window, callback: Callable[[], None]) -> None:
    """Executa callback ao pressionar Escape."""
    def _on_key(_w, event):
        if event.keyval == Gdk.KEY_Escape:
            callback()
            return True
        return False

    win.connect("key-press-event", _on_key)


def load_brand_logo(size: int = 18) -> Optional[Gtk.Image]:
    """Carrega o icone/logo ViaUnix redimensionado suavemente, se disponivel."""
    for path in LOGO_PATHS:
        if os.path.isfile(path):
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
                return Gtk.Image.new_from_pixbuf(pixbuf)
            except Exception:
                continue
    return None


def build_header_row(
    win: Gtk.Window,
    badge_text: str,
    on_close: Callable[[], None],
) -> Gtk.EventBox:
    """Constroi barra superior arrastavel com logo ViaUnix, pilula de categoria e botao fechar."""
    drag_box = Gtk.EventBox()
    drag_box.set_visible_window(False)
    make_draggable(win, drag_box)

    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    drag_box.add(row)

    brand = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    logo = load_brand_logo(18)
    if logo is not None:
        brand.pack_start(logo, False, False, 0)

    pill = Gtk.Label(label=badge_text)
    pill.get_style_context().add_class("vx-brand-pill")
    brand.pack_start(pill, False, False, 0)
    row.pack_start(brand, False, False, 0)

    btn_close = Gtk.Button(label="✕")
    btn_close.get_style_context().add_class("vx-close")
    btn_close.set_valign(Gtk.Align.CENTER)
    btn_close.set_halign(Gtk.Align.CENTER)
    btn_close.set_can_focus(False)
    btn_close.set_tooltip_text("Fechar e recusar")
    btn_close.connect("clicked", lambda _b: on_close())
    row.pack_end(btn_close, False, False, 0)

    return drag_box


def build_detail_row(label: str, value: str, *, chip: bool = False) -> Gtk.Box:
    """Linha de informacao estruturada (rotulo em caixa alta + valor destacado)."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    k = Gtk.Label(label=label)
    k.get_style_context().add_class("vx-field-k")
    k.set_xalign(0.0)
    k.set_valign(Gtk.Align.CENTER)
    box.pack_start(k, False, False, 0)

    v = Gtk.Label(label=value)
    v.get_style_context().add_class("vx-operator-chip" if chip else "vx-field-v")
    v.set_xalign(1.0)
    v.set_line_wrap(True)
    v.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    v.set_max_width_chars(34)
    v.set_justify(Gtk.Justification.RIGHT)
    box.pack_end(v, not chip, not chip, 0)
    return box


class IconBadge(Gtk.DrawingArea):
    """Badge circular com icone vetorial Cairo estilo moderno (lock, reboot, shutdown, remote)."""

    ACCENTS = {
        "sky": (0.220, 0.741, 0.973),      # #38bdf8
        "amber": (0.961, 0.620, 0.043),    # #f59e0b
        "rose": (0.957, 0.247, 0.369),     # #f43f5e
        "emerald": (0.063, 0.725, 0.506),  # #10b981
    }

    def __init__(self, kind: str, accent: str = "sky", size: int = 48) -> None:
        super().__init__()
        self.kind = kind
        self.rgb = self.ACCENTS.get(accent, self.ACCENTS["sky"])
        self.size = size
        self.set_size_request(size, size)
        self.set_valign(Gtk.Align.START)
        self.connect("draw", self._on_draw)

    def _on_draw(self, _widget, cr) -> bool:
        if cairo is None:
            return False
        s = float(self.size)
        cx = s / 2.0
        cy = s / 2.0
        r = (s / 2.0) - 1.5
        rr, gg, bb = self.rgb

        # Fundo circular translucido com gradiente suave
        grad = cairo.RadialGradient(cx, cy - r * 0.35, 2.0, cx, cy, r)
        grad.add_color_stop_rgba(0.0, rr, gg, bb, 0.26)
        grad.add_color_stop_rgba(1.0, rr, gg, bb, 0.10)
        cr.arc(cx, cy, r, 0, 2.0 * math.pi)
        cr.set_source(grad)
        cr.fill_preserve()

        # Aro sutil
        cr.set_source_rgba(rr, gg, bb, 0.42)
        cr.set_line_width(1.2)
        cr.stroke()

        # Icone vetorial centralizado em coordenadas 24x24
        cr.save()
        scale = s / 48.0
        cr.translate(cx - 12.0 * scale, cy - 12.0 * scale)
        cr.scale(scale, scale)
        cr.set_source_rgba(min(1.0, rr + 0.18), min(1.0, gg + 0.18), min(1.0, bb + 0.18), 1.0)
        cr.set_line_width(2.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)

        if self.kind == "lock":
            self._draw_lock(cr)
        elif self.kind == "reboot":
            self._draw_reboot(cr)
        elif self.kind == "shutdown":
            self._draw_shutdown(cr)
        else:
            self._draw_remote(cr)

        cr.restore()
        return False

    @staticmethod
    def _rounded_rect(cr, x: float, y: float, w: float, h: float, rad: float) -> None:
        cr.new_sub_path()
        cr.arc(x + w - rad, y + rad, rad, -math.pi / 2, 0)
        cr.arc(x + w - rad, y + h - rad, rad, 0, math.pi / 2)
        cr.arc(x + rad, y + h - rad, rad, math.pi / 2, math.pi)
        cr.arc(x + rad, y + rad, rad, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_lock(self, cr) -> None:
        # Corpo do cadeado
        self._rounded_rect(cr, 5.0, 11.0, 14.0, 9.5, 2.2)
        cr.stroke()
        # Arco superior
        cr.new_sub_path()
        cr.move_to(8.0, 11.0)
        cr.line_to(8.0, 8.0)
        cr.arc(12.0, 8.0, 4.0, math.pi, 2.0 * math.pi)
        cr.line_to(16.0, 11.0)
        cr.stroke()
        # Ponto da fechadura
        cr.arc(12.0, 15.6, 1.25, 0, 2.0 * math.pi)
        cr.fill()

    @staticmethod
    def _draw_reboot(cr) -> None:
        # Arco circular de reinicio (estilo RotateCw)
        cr.new_sub_path()
        cr.arc(12.0, 12.0, 7.2, 0.16 * math.pi, 1.78 * math.pi)
        cr.stroke()
        # Ponta da seta exatamente no fim do arco (17.55, 7.41)
        cr.move_to(17.55, 3.6)
        cr.line_to(17.55, 7.41)
        cr.line_to(13.8, 7.41)
        cr.stroke()

    @staticmethod
    def _draw_shutdown(cr) -> None:
        # Haste superior
        cr.move_to(12.0, 3.8)
        cr.line_to(12.0, 11.4)
        cr.stroke()
        # Arco aberto no topo
        cr.new_sub_path()
        cr.arc(12.0, 12.5, 7.0, -0.28 * math.pi, 1.28 * math.pi)
        cr.stroke()

    def _draw_remote(self, cr) -> None:
        # Monitor
        self._rounded_rect(cr, 3.2, 4.5, 17.6, 11.8, 2.2)
        cr.stroke()
        # Base do monitor
        cr.move_to(8.5, 19.6)
        cr.line_to(15.5, 19.6)
        cr.move_to(12.0, 16.3)
        cr.line_to(12.0, 19.6)
        cr.stroke()
        # Cursor / indicador interno
        cr.move_to(9.6, 8.4)
        cr.line_to(14.8, 10.4)
        cr.line_to(12.2, 11.4)
        cr.line_to(11.0, 13.6)
        cr.close_path()
        cr.stroke()


class LiveDot(Gtk.DrawingArea):
    """Indicador luminoso pulsante desenhado com Cairo (para barra de acesso remoto)."""

    def __init__(self, size: int = 14) -> None:
        super().__init__()
        self.size = size
        self.phase = 0.0
        self.set_size_request(size, size)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._on_draw)

    def advance(self, step: float = 0.22) -> None:
        self.phase = (self.phase + step) % (2.0 * math.pi)
        self.queue_draw()

    def _on_draw(self, _widget, cr) -> bool:
        if cairo is None:
            return False
        s = float(self.size)
        cx = s / 2.0
        cy = s / 2.0
        pulse = 0.5 + 0.5 * math.sin(self.phase)

        # Halo externo suave
        halo_r = 3.6 + 2.8 * pulse
        cr.arc(cx, cy, halo_r, 0, 2.0 * math.pi)
        cr.set_source_rgba(0.937, 0.267, 0.267, 0.14 + 0.26 * pulse)
        cr.fill()

        # Nucleo solido vermelho vivo
        cr.arc(cx, cy, 3.2, 0, 2.0 * math.pi)
        cr.set_source_rgba(0.973, 0.345, 0.345, 0.95)
        cr.fill()
        return False
