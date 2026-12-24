# SPDX-License-Identifier: GPL-3.0-only
"""Chrome drawn on Kitty screens alongside the upstream terminal surfaces."""
import math
import os
import subprocess
import weakref
from pathlib import Path
from tempfile import TemporaryFile

from .conf.utils import KeyAction
from .constants import defconf
from .fast_data_types import (
    DECAWM, GLFW_MOUSE_BUTTON_LEFT, GLFW_PRESS, GLFW_RELEASE, Face, Screen, TOP_EDGE,
    WINDOW_MAXIMIZED, WINDOW_MINIMIZED, add_timer, capture_kitilix_tab, change_os_window_state,
    current_fonts, get_boss, get_options, get_os_window_geometry, remove_timer, set_kitilix_sidebar_data,
    set_kitilix_sidebar_image, set_kitilix_sidebar_visible, toggle_maximized, truncate_point_for_length,
    viewport_for_window, wakeup_main_loop, wcswidth,
)
from .kitilix_session import LAYOUT, PREFERENCES, panes, preferences, save_layout, write_json
from .rgb import to_color

TOOLBAR_LEFT = (
    ("sidebar", "▾", "Mostra / nascondi le miniature delle schede"),
    ("tab", "+", "Nuova scheda"),
    ("vertical", "\uf0db", "Divisore verticale · pannelli affiancati"),
    ("horizontal", "⊟", "Divisore orizzontale · pannelli sovrapposti"),
)
TOOLBAR_RIGHT = (
    ("menu", "\uf0c9", "Menu della sessione"),
    ("minimize", "−", "Minimizza finestra"),
    ("maximize", "\uf2d0", "Massimizza / ripristina finestra"),
    ("close-os", "×", "Chiudi finestra"),
)
TOOLBAR_TIPS = {action: tip for action, _, tip in TOOLBAR_LEFT + TOOLBAR_RIGHT}

BASE = 0x222B35
BUTTON = 0x2F3946
SIDE = 0x1D2731
TEXT = 0xE5EEF4
MUTED = 0xAAC0CA
TEAL = 0x77DFD1
HIGHLIGHT = 0x33525A
CLOSE_FG = 0xF3ADB1
CLOSE_CELLS = 2
TOOLBAR_ROWS = 2


def toolbar_buttons(columns):
    gap = int(columns >= 46)
    width = 4 if gap else 3 if columns >= 24 else 2
    left, right = [], []
    right_start = columns - len(TOOLBAR_RIGHT) * (width + gap)
    for i, (action, icon, _) in enumerate(TOOLBAR_RIGHT):
        start = right_start + i * (width + gap)
        if start >= 0:
            right.append((action, icon, start, width))

    start = gap
    for action, icon, _ in TOOLBAR_LEFT:
        size = 9 if action == "sidebar" and gap else width
        if start + size > right_start:
            break
        left.append((action, icon, start, size))
        start += size + (gap if action != "sidebar" else 0)
    return left, right


def cell_text(text, width):
    text = "".join(c if c.isprintable() or 0xE000 <= ord(c) <= 0xF8FF else " " for c in str(text))
    end = truncate_point_for_length(text, width)
    if end < len(text) and width > 1:
        return text[:truncate_point_for_length(text, width - 1)] + "…"
    return text[:end]


def draw(screen, row, column, text, fg=TEXT, bg=BASE, bold=False):
    if column >= screen.columns:
        return
    cursor = screen.cursor
    cursor.x, cursor.y = column, row
    cursor.fg, cursor.bg = (fg << 8) | 2, (bg << 8) | 2
    cursor.bold, cursor.italic = bold, False
    screen.draw(cell_text(text, screen.columns - column))


def draw_close_button(screen, column, bg):
    cursor = screen.cursor
    style = cursor.fg, cursor.bg, cursor.bold, cursor.italic
    draw(screen, cursor.y, column, " ×", CLOSE_FG, bg, bold=True)
    cursor.fg, cursor.bg, cursor.bold, cursor.italic = style


def draw_toolbar_label(screen, column, text, fg, bg, width=0, numerator=3, denominator=4, bold=False):
    cursor = screen.cursor
    cursor.x, cursor.y = column, 0
    cursor.fg, cursor.bg = (fg << 8) | 2, (bg << 8) | 2
    cursor.bold, cursor.italic = bold, False
    screen.draw_kitilix_label(text, width, numerator, denominator)


def install_watchers():
    from .window import global_watchers

    global_watchers.set_extra(str(Path(__file__).with_name("kitilix_watch.py")))


class Chrome:
    def __init__(self, manager):
        self.manager = weakref.proxy(manager)
        self.os_window_id = manager.os_window_id
        self.hover = self.tooltip_timer = self.pressed = None
        self.close_press = None
        self.context_menu = None
        self.tip = self.status = ""
        self.status_timer = None
        self.scroll_offset = 0
        self.sidebar = None
        self.sidebar_top = self.cell_height = 0
        self.sidebar_rows = {}
        self.sidebar_signature = None
        self.sidebar_state = None
        self.sidebar_dirty = True
        self.previews = {}
        self.shown_previews = ()
        self.preview_timer = None
        self.preview_height = 0
        self.show_sidebar = preferences()["sidebar"]
        set_kitilix_sidebar_visible(self.os_window_id, self.show_sidebar)

    def destroy(self):
        if self.context_menu is not None:
            self.context_menu.terminate()
        for timer in (self.tooltip_timer, self.status_timer, self.preview_timer):
            if timer is not None:
                remove_timer(timer)

    def refresh(self):
        self.manager.mark_tab_bar_dirty()
        wakeup_main_loop()

    def invalidate_sidebar(self):
        self.sidebar_dirty = True
        self.refresh()

    def report(self, text):
        if self.status_timer is not None:
            remove_timer(self.status_timer)
        self.status = text
        self.status_timer = add_timer(self.clear_status, 3.0, False)
        self.refresh()

    def clear_status(self, _timer):
        self.status_timer = None
        self.status = ""
        self.refresh()

    def set_hover(self, button):
        if button == self.hover:
            return
        if self.tooltip_timer is not None:
            remove_timer(self.tooltip_timer)
            self.tooltip_timer = None
        self.hover = button
        self.tip = ""
        if button is not None:
            self.tooltip_timer = add_timer(self.show_tooltip, 0.40, False)
        self.refresh()

    def show_tooltip(self, _timer):
        self.tooltip_timer = None
        if self.hover is not None:
            self.tip = TOOLBAR_TIPS[self.hover]
            self.refresh()

    def pointer_left(self):
        self.pressed = None
        self.set_hover(None)

    def layout_sidebar(self):
        central, _, _, _, cell_width, cell_height = viewport_for_window(self.os_window_id)
        lines = central.height // cell_height
        columns = central.left // cell_width
        if not columns or lines < 2:
            if self.sidebar is not None:
                set_kitilix_sidebar_data(self.os_window_id, None, 0, 0, 0, 0)
                self.sidebar = None
                self.previews.clear()
                self.shown_previews = ()
                self.sidebar_rows.clear()
            return
        geometry = (columns, lines, cell_width, cell_height, central.top)
        if geometry != self.sidebar_state or self.sidebar is None:
            self.sidebar_state = geometry
            s = self.sidebar = Screen(None, lines, columns, 0, cell_width, cell_height)
            s.reset_mode(DECAWM)
            s.color_profile.default_bg = to_color("#1d2731")
            s.color_profile.default_fg = to_color("#e5eef4")
            self.sidebar_top, self.cell_height = central.top, cell_height
            self.previews.clear()
            self.shown_previews = ()
            self.sidebar_dirty = True
            set_kitilix_sidebar_data(self.os_window_id, s, 0, central.top, central.left, central.top + lines * cell_height)

    def update(self):
        bar = self.manager.tab_bar
        if bar.laid_out_once and bar.tab_bar_edge == TOP_EDGE:
            self.draw_toolbar(bar.screen)
        if self.sidebar is not None:
            self.update_sidebar()

    def draw_toolbar(self, screen):
        left, right = toolbar_buttons(screen.columns)
        for row in range(TOOLBAR_ROWS):
            draw(screen, row, 0, " " * screen.columns)
        tab = self.manager.active_tab
        for action, icon, start, width in left + right:
            highlighted = action == self.hover or (action == "sidebar" and self.show_sidebar)
            fg, bg = (TEAL, HIGHLIGHT) if highlighted else (TEXT, BUTTON)
            if action == "close-os":
                fg, bg = (TEXT, 0x843E48) if highlighted else (CLOSE_FG, BUTTON)
            elif action == "maximize":
                geometry = get_os_window_geometry(self.os_window_id)
                if geometry and geometry["state"] == WINDOW_MAXIMIZED:
                    icon = "\uf2d2"
            for row in range(TOOLBAR_ROWS):
                draw(screen, row, start, " " * width, fg, bg)
            if action == "sidebar" and width == 9 and tab is not None:
                count = cell_text(f"{self.manager.active_tab_idx + 1} / {len(self.manager)}", 6)
                draw_toolbar_label(screen, start, count, fg, bg, 3, 1, 2)
                draw_toolbar_label(screen, start + 6, icon, fg, bg, 1)
            else:
                draw_toolbar_label(screen, start + (width - 2) // 2, icon, fg, bg, 1)

        left_inset = left[-1][2] + left[-1][3] + 1 if left else 0
        right_inset = screen.columns - right[0][2] + 1 if right else 0
        text_width = screen.columns - 2 * max(left_inset, right_inset)
        if text_width >= 2:
            message = self.status or self.tip
            title = f"Kitilix · {tab.effective_title}" if tab is not None else "Kitilix"
            remaining = text_width - text_width % 2
            text = cell_text(message or title, remaining)
            labels = []
            # Kitty supports seven cells per label before applying the 2-row scale.
            while text and remaining:
                if remaining <= 14:
                    part, text = cell_text(text, remaining), ""
                else:
                    end = truncate_point_for_length(text, 14)
                    part, text = text[:end], text[end:]
                width = (wcswidth(part) + 1) // 2
                labels.append((part, width))
                remaining -= 2 * width
            column = screen.columns // 2 - sum(width for _, width in labels)
            for part, width in labels:
                draw_toolbar_label(screen, column, part, TEAL if message else TEXT, BASE,
                                   width, 1, 2, bold=not message)
                column += 2 * width
        screen.cursor.fg = screen.cursor.bg = 0
        screen.cursor.y = screen.lines - 1

    def update_sidebar(self):
        s = self.sidebar
        active = self.manager.active_tab
        cards = [(tab, panes(tab)) for tab in self.manager]
        signature = (
            active.id if active else 0,
            tuple((tab.id, tab.name, len(windows), tab.active_window_for_cwd.id if tab.active_window_for_cwd else 0,
                   tuple(w.title for w in windows)) for tab, windows in cards),
        )
        if signature == self.sidebar_signature and not self.sidebar_dirty:
            return
        self.sidebar_signature = signature
        self.sidebar_dirty = False

        cols, lines, cell_width, cell_height, _ = self.sidebar_state
        preview_rows = min(6, max(1, lines - 6))
        self.preview_height = preview_rows * cell_height
        card_height = preview_rows + 4
        capacity = max(0, (lines - 2) // card_height)
        self.scroll_offset = min(self.scroll_offset, max(0, len(cards) - capacity))
        card_ids = {tab.id for tab, _ in cards}
        self.previews = {key: value for key, value in self.previews.items() if key in card_ids}
        self.sidebar_rows.clear()
        home = str(Path.home())
        for row in range(lines):
            draw(s, row, 0, " " * cols, TEXT, SIDE)
        draw(s, 0, 1, f"Schede  {len(cards)}", TEAL, SIDE, True)
        draw(s, 1, 1, "↻  Aggiorna miniature", MUTED, SIDE)

        images = []
        visible = cards[self.scroll_offset:self.scroll_offset + capacity]
        for index, (tab, windows) in enumerate(visible):
            row = 2 + index * card_height
            focused = tab is active
            bg = HIGHLIGHT if focused else BASE
            for line in range(row, row + card_height - 1):
                draw(s, line, 0, " " * cols, TEXT, bg)
                self.sidebar_rows[line] = tab.id
            window = tab.active_window_for_cwd
            title = tab.name or (window.title if window else tab.effective_title)
            if not tab.name and title.startswith(("/", "~/")):
                title = Path(title).name or title
            draw(s, row, 1, f"{self.scroll_offset + index + 1}  {title}", TEXT, bg, True)
            label = "1 pannello" if len(windows) == 1 else f"{len(windows)} pannelli"
            if window:
                process = os.path.basename(window.get_exe_of_child())
                if process:
                    label += f" · {process}"
                cwd = window.get_cwd_of_child() or window.child.cwd
                if cwd == home or cwd.startswith(home + "/"):
                    cwd = "~" + cwd[len(home):]
                while wcswidth(cwd) > cols - 2 and "/" in cwd:
                    cwd = "…" + cwd.partition("/")[2]
                draw(s, row + 2, 1, cwd, MUTED, bg)
            draw(s, row + 1, 1, label, TEAL if focused else MUTED, bg)
            if preview := self.previews.get(tab.id):
                images.append((row + 3, preview))
            elif tab.id not in self.previews:
                draw(s, row + 3, 1, "Acquisizione…", MUTED, bg)
            else:
                draw(s, row + 3, 1, "Anteprima non disponibile", MUTED, bg)

        if tuple(images) != self.shown_previews:
            self.shown_previews = tuple(images)
            set_kitilix_sidebar_image(self.os_window_id, 0, b"", 0, 0, 0, 0, 0, 0)
            if active is not None and (window := active.active_window) is not None:
                for row, (pixels, width, height) in images:
                    columns = min(cols - 2, max(1, round(width / cell_width)))
                    rows = min(preview_rows, max(1, round(height / cell_height)))
                    set_kitilix_sidebar_image(self.os_window_id, window.id, pixels, width, height,
                                              row, (cols - columns) // 2, columns, rows)
        if self.preview_timer is None and any(tab.id not in self.previews for tab, _ in visible):
            self.preview_timer = add_timer(self.capture_visible_tabs, 0.06, False)

    def capture_visible_tabs(self, _timer):
        self.preview_timer = None
        if self.sidebar is None:
            return
        cols, _, cell_width, _, _ = self.sidebar_state
        for tab_id in dict.fromkeys(self.sidebar_rows.values()):
            if tab_id in self.previews:
                continue
            preview = capture_kitilix_tab(self.os_window_id, tab_id, (cols - 2) * cell_width, self.preview_height)
            if preview:
                pixels, width, height = preview
                stride = width * 4
                pixels = b"".join(pixels[y:y + stride] for y in range(len(pixels) - stride, -1, -stride))
                preview = pixels, width, height
            self.previews[tab_id] = preview
        self.invalidate_sidebar()

    def scroll(self, delta):
        self.scroll_offset = max(0, self.scroll_offset + (-1 if delta > 0 else 1))
        self.invalidate_sidebar()

    def mouse(self, x, y, button, action, in_sidebar):
        if in_sidebar:
            self.set_hover(None)
            if self.sidebar is None:
                return
            row = math.floor((y - self.sidebar_top) / self.cell_height)
            target = ("preview", 0) if row == 1 else ("focus-tab", self.sidebar_rows.get(row, 0))
        else:
            bar = self.manager.tab_bar
            if not bar.contains(x, y) or y >= bar.window_geometry.top + TOOLBAR_ROWS * bar.cell_height:
                self.pointer_left()
                return
            column = (int(x) - bar.window_geometry.left) // bar.cell_width
            left, right = toolbar_buttons(bar.screen.columns)
            target = next(((action, 0) for action, _, start, width in left + right
                           if start <= column < start + width), None)
            self.set_hover(target[0] if target else None)
        if button == GLFW_MOUSE_BUTTON_LEFT:
            if action == GLFW_PRESS:
                self.pressed = target
            elif action == GLFW_RELEASE:
                pressed, self.pressed = self.pressed, None
                if target is not None and pressed == target:
                    self.activate(*target)

    def close_mouse(self, x, y, action, in_tab_bar, window_id):
        target = None
        boss = get_boss()
        bar = self.manager.tab_bar
        if in_tab_bar and bar.contains(x, y):
            column, row, _ = bar.cell_at(x, y)
            for extent in bar.tab_extents:
                if extent.y.start == row and extent.x.end - extent.close_width <= column < extent.x.end:
                    target = "tab", extent.tab_id
                    break
        elif window_id and (window := boss.window_id_map.get(window_id)) is not None:
            title = window._title_bar_screen
            if title is not None:
                g = title.geometry
                close_start = g.left + (title.screen.columns - CLOSE_CELLS) * title.cell_width
                if close_start <= x < g.right and g.top <= y < g.bottom:
                    target = "pane", window_id
        if action == GLFW_PRESS:
            self.close_press = target
            return target is not None
        pressed, self.close_press = self.close_press, None
        if pressed is not None and pressed == target:
            element, ident = pressed
            if element == "tab" and (tab := self.manager.tab_for_id(ident)) is not None:
                boss.close_tab(tab)
            elif element == "pane" and (window := boss.window_id_map.get(ident)) is not None:
                boss.dispatch_action(KeyAction("close_window_with_confirmation", (True,)), window, "Mouse")
        return pressed is not None

    def open_context_menu(self, window):
        fonts = current_fonts(self.os_window_id)
        icons = []
        for _, glyph, _ in TOOLBAR_LEFT[2:]:
            face = next(face for face in (fonts["medium"], *fonts["symbol"], *fonts["fallback"])
                        if face.has_codepoint(ord(glyph)))
            icon = Face(path=face.path)
            size = fonts["font_sz_in_pts"] * 1.5
            icon.set_size(size, fonts["logical_dpi_x"], fonts["logical_dpi_y"])
            pixels, width, height = icon.render_codepoint(ord(glyph), TEXT)
            max_width = math.ceil(self.manager.tab_bar.cell_width * 1.5)
            if width > max_width:
                icon.set_size(size * max_width / width, fonts["logical_dpi_x"], fonts["logical_dpi_y"])
                pixels, width, height = icon.render_codepoint(ord(glyph), TEXT)
            icons.append(f"{width},{height},{pixels.hex()}")
        result = TemporaryFile()
        helper = Path(__file__).with_name("kitilix_menu.py")
        try:
            process = subprocess.Popen(
                ("/usr/bin/python3", "-I", str(helper), str(int(window.has_selection())), *icons),
                stdout=result, env={**os.environ, "GDK_BACKEND": "x11"},
            )
        except OSError:
            result.close()
            raise
        self.context_menu = process
        window_id = window.id

        def selected(status, error):
            if self.context_menu is process:
                self.context_menu = None
            process.returncode = status
            with result:
                result.seek(0)
                action = result.read().decode().strip()
            boss = get_boss()
            target = boss.window_id_map.get(window_id)
            if status or error or target is None:
                return
            if action in ("copy_to_clipboard", "paste_from_clipboard"):
                boss.dispatch_action(KeyAction(action, ()), target, "Mouse")
            elif action in ("vertical", "horizontal"):
                boss.set_active_window(target)
                self.activate(action)
            elif action == "select_all":
                screen = target.screen
                target.finish_scroll_animation()
                scrolled_by = screen.scrolled_by
                target.scroll_home()
                screen.start_selection(0, 0)
                target.scroll_end()
                screen.update_selection(screen.columns - 1, screen.lines - 1)
                if screen.is_main_linebuf() and scrolled_by:
                    screen.scroll(scrolled_by, True)
                screen.mark_as_dirty()
                self.refresh()

        get_boss().monitor_pid(process.pid, selected)

    def activate(self, action, tab_id=0):
        boss = get_boss()
        tab = self.manager.active_tab
        if tab is None:
            return
        if action in ("new", "vertical", "horizontal"):
            tab.goto_layout("splits")
            location = {"new": "split", "vertical": "vsplit", "horizontal": "hsplit"}[action]
            boss.new_window_with_cwd(f"!{location}")
        elif action == "tab":
            boss.new_tab_with_cwd()
        elif action == "close-os":
            boss.confirm_os_window_close(self.os_window_id)
        elif action == "maximize":
            toggle_maximized(self.os_window_id)
        elif action == "minimize":
            change_os_window_state(WINDOW_MINIMIZED, self.os_window_id)
        elif action == "sidebar":
            self.show_sidebar = not self.show_sidebar
            set_kitilix_sidebar_visible(self.os_window_id, self.show_sidebar)
            self.manager.resize()
            try:
                write_json(PREFERENCES, {**preferences(), "sidebar": self.show_sidebar})
            except OSError as error:
                boss.show_error("Preferenze di Kitilix", str(error))
        elif action == "focus-tab" and (target := self.manager.tab_for_id(tab_id)):
            self.manager.set_active_tab(target)
        elif action == "preview":
            self.previews.clear()
            self.invalidate_sidebar()
        elif action == "menu":
            actions = {"n": "new", "d": "layout", "s": "save", "p": "preferences"}
            boss.choose("Menu della sessione",
                        lambda key: self.activate(actions[key]) if key in actions else None,
                        "n:Nuovo terminale", "d:Disposizioni dei pannelli", "s:Salva layout", "p:Preferenze")
        elif action == "layout":
            layouts = {"s": "splits", "a": "horizontal", "v": "vertical", "g": "grid", "u": "stack"}
            boss.choose("Disposizione dei pannelli",
                        lambda key: tab.goto_layout(layouts[key]) if key in layouts else None,
                        "s:Suddivisioni", "a:Affiancati", "v:Sovrapposti", "g:Griglia", "u:Un solo pannello")
        elif action == "save":
            try:
                save_layout(self.manager)
                self.report(f"Layout salvato · {LAYOUT.name}")
            except OSError as error:
                boss.show_error("Salvataggio del layout", str(error))
        elif action == "preferences":
            self.open_preferences()

    def open_preferences(self):
        boss = get_boss()
        prefs = preferences()
        restore = "attivo" if prefs["restore"] else "disattivo"

        def selected(key):
            if key in ("a", "d", "r"):
                delta = {"a": ("+", 1), "d": ("-", 1), "r": (None, 0)}
                boss.change_font_size(False, *delta[key])
            elif key == "l":
                try:
                    write_json(PREFERENCES, {**prefs, "restore": not prefs["restore"]})
                    self.report("Ripristino all’avvio " + ("disattivato" if prefs["restore"] else "attivato"))
                except OSError as error:
                    boss.show_error("Preferenze di Kitilix", str(error))
            elif key == "c":
                boss.edit_file(defconf)
            elif key == "n":
                boss.load_config_file()

        boss.choose("Preferenze di Kitilix", selected,
                    "a:Aumenta carattere", "d:Diminuisci carattere", "r:Ripristina carattere",
                    f"l:Ripristino all’avvio ({restore})", "c:Modifica configurazione", "n:Ricarica configurazione")
