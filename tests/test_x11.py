#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Drive real Kitilix windows with X11 input and inspect Kitty state and pixels."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic, sleep

from PIL import Image, ImageChops, ImageDraw, ImageGrab

ROOT = Path(__file__).resolve().parents[1]
KITTEN = Path(os.environ.get("KITILIX_TEST_KITTEN", ROOT / ".build/engine/kitty/launcher/kitten")).resolve()
LAUNCHER = Path(os.environ.get("KITILIX_TEST_LAUNCHER", ROOT / "run.sh")).resolve()


def command(*args, **kwargs):
    return subprocess.check_output(args, timeout=8, **kwargs)


def wait_for(check, description, timeout=8):
    end = monotonic() + timeout
    while monotonic() < end:
        if result := check():
            return result
        sleep(0.07)
    raise AssertionError(description)


class App:
    def __init__(self, base, *args, shell="/bin/bash --noprofile --norc"):
        self.base = base
        conf = base / "config/kitilix"
        conf.mkdir(parents=True, exist_ok=True)
        self.saved = conf / "layout.json"
        self.preferences = conf / "preferences.json"
        self.socket = base / "rc"
        (conf / "kitty.conf").write_text(
            f"shell {shell}\nallow_remote_control socket-only\nlisten_on unix:{self.socket}\n"
            "linux_display_server x11\nremember_window_size no\n"
            "cursor_blink_interval 0\nenable_audio_bell no\n"
        )
        self.log = base / "kitilix.log"
        env = {**os.environ, "XDG_CONFIG_HOME": str(base / "config"), "XDG_CACHE_HOME": str(base / "cache")}
        with self.log.open("ab") as log:
            self.process = subprocess.Popen((str(LAUNCHER), *args), cwd=base, env=env, stdout=log, stderr=log)
        self.engine_pid = None
        self.runtime = None

    def __enter__(self):
        try:
            socket = wait_for(self.find_socket, "Socket del test assente")
            self.engine_pid = int(socket.name.rpartition("-")[2])
            self.address = f"unix:{socket}"
            self.wid = command("xdotool", "search", "--sync", "--onlyvisible", "--pid",
                               str(self.engine_pid)).decode().splitlines()[-1]
            if self.engine_pid != self.process.pid:
                proc = Path("/proc") / str(self.engine_pid)
                engine = (proc / "exe").readlink().parents[2]
                self.runtime = engine.parent
                assert self.runtime.stat().st_mode & 0o777 == 0o700, "Runtime temporaneo privato"
                assert not (engine / "kitty/glfw-wayland.so").exists(), "Runtime esclusivamente X11"
                python_lib, = (engine / "python/lib").glob("libpython3.*.so.1.0")
                assert str(python_lib) in (proc / "maps").read_text(), "Interprete Python incorporato"
            self.x("windowfocus", self.wid)
            self.measure_cells()
            return self
        except BaseException:
            self.__exit__(*sys.exc_info())
            raise

    def find_socket(self):
        for candidate in self.base.glob(f"{self.socket.name}-*"):
            pid = candidate.name.rpartition("-")[2]
            if pid.isdecimal() and (Path("/proc") / pid).is_dir() and candidate.is_socket():
                return candidate
        return None

    def __exit__(self, exc, *_):
        if self.process.poll() is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=4)
        if exc is not None:
            print(self.log.read_text(), file=sys.stderr)
        log = self.log.read_text()
        if exc is None and self.runtime:
            assert not self.runtime.exists(), "Pulizia del runtime incorporato"
        if exc is None and "Traceback (most recent call last)" in log:
            raise AssertionError(log)

    def measure_cells(self):
        pane = wait_for(self.active_pane, "Terminale attivo assente")
        with self.shot("measure", pane["id"]) as img:
            self.cw = img.width // pane["columns"]
            self.ch = img.height // pane["lines"]

    def x(self, *args):
        return command("xdotool", *map(str, args))

    def remote(self, *args):
        return command(str(KITTEN), "@", "--to", self.address, *map(str, args)).decode()

    def tabs(self):
        return json.loads(self.remote("ls"))[0]["tabs"]

    def active_tab(self):
        return next((tab for tab in self.tabs() if tab["is_active"]), None)

    def active_pane(self):
        tab = self.active_tab()
        return next((pane for pane in tab["windows"] if pane["is_active"]), None) if tab else None

    def click(self, x, y, button=1):
        self.x("mousemove", "--window", self.wid, x, y, "click", button)

    def size(self):
        fields = dict(line.split("=", 1) for line in self.x("getwindowgeometry", "--shell", self.wid).decode().splitlines())
        return int(fields["WIDTH"]), int(fields["HEIGHT"])

    def toolbar_x(self, action):
        columns, extra = divmod(self.size()[0], self.cw)
        if columns >= 46:
            column = {"sidebar": 5, "tab": 11, "vertical": 16, "horizontal": 21,
                      "menu": columns - 18, "minimize": columns - 13,
                      "maximize": columns - 8, "close-os": columns - 3}[action]
        else:
            width = 2 if columns < 24 else 3
            index = {"sidebar": 0, "tab": 1, "vertical": 2, "horizontal": 3,
                     "menu": -4, "minimize": -3, "maximize": -2, "close-os": -1}[action]
            column = (columns if index < 0 else 0) + width * index + width // 2
        return extra // 2 + column * self.cw + self.cw // 2

    def toolbar(self, action):
        self.click(self.toolbar_x(action), self.ch)

    def close_mark(self, row, left, right):
        with self.shot("pulsanti-chiudi") as screenshot:
            img = screenshot.convert("RGB")
        for x in range(right - 1, left - 1, -1):
            for y in range(row * self.ch, (row + 1) * self.ch):
                r, g, _ = img.getpixel((x, y))
                if r > 145 and r - g > 35:
                    return x, y
        raise AssertionError(f"X assente nella riga {row} fra {left} e {right}")

    def toolbar_menu(self, key):
        count = len(self.active_tab()["windows"])
        self.toolbar("menu")
        self.pane_count(count + 1)
        # A pane can exist before the ask kitten has entered its input loop.
        # This is particularly visible on fast CI machines after a resize.
        def menu_ready():
            pane = self.active_pane()
            return pane and "Preferenze" in self.contents(pane["id"])
        wait_for(menu_ready, "Menu della sessione pronto")
        sleep(0.20)
        self.key(key)

    def shot(self, name, pane_id=None):
        path = self.base / f"{name}.png"
        match = (f"--match=id:{pane_id}",) if pane_id is not None else ()
        self.remote("screenshot", *match, path)
        return Image.open(path)

    def type(self, text):
        self.x("type", "--clearmodifiers", "--delay", 1, text)

    def key(self, *keys):
        self.x("key", "--clearmodifiers", *keys)

    def send(self, text, pane_id=None):
        pane_id = self.active_pane()["id"] if pane_id is None else pane_id
        self.remote("send-text", f"--match=id:{pane_id}", text)

    def contents(self, pane_id, history=False):
        return self.remote("get-text", f"--match=id:{pane_id}", "--extent=all" if history else "--extent=screen")

    def pane_count(self, count):
        return wait_for(lambda: (tab := self.active_tab()) and len(tab["windows"]) == count and tab,
                        f"Attesi {count} pannelli")

    def layout(self, key, expected):
        self.toolbar_menu("d")
        sleep(0.20)  # allow the Kitty ask process to enter its event loop
        self.key(key)
        return wait_for(lambda: (tab := self.active_tab()) and tab["layout"] == expected and tab, expected)

    def drag(self, x0, y0, x1, y1):
        self.x("mousemove", "--window", self.wid, x0, y0, "mousedown", 1)
        sleep(0.10)
        self.x("mousemove", "--window", self.wid, (x0 + x1) // 2, (y0 + y1) // 2)
        sleep(0.15)
        self.x("mousemove", "--window", self.wid, x1, y1)
        sleep(0.18)
        self.x("mouseup", 1)


def pane_pids(tab):
    return {pane["id"]: pane["pid"] for pane in tab["windows"]}


def neighbors(tab):
    return {pane["id"]: pane["neighbors"] for pane in tab["windows"]}


def check_context_menu(base):
    with App(base) as app:
        pane = app.active_pane()["id"]
        subprocess.run(("xclip", "-silent", "-selection", "clipboard"), input=b"PRIMA-MENU", check=True,
                       timeout=5, stderr=subprocess.DEVNULL)

        def menus():
            found = subprocess.run(("xdotool", "search", "--onlyvisible", "--classname", "^kitilix-menu$"),
                                   capture_output=True, timeout=5)
            return found.stdout.decode().splitlines()

        def popup(x=None, y=None, shift=False):
            if shift:
                app.x("keydown", "Shift_L")
            try:
                app.click(x or app.cw * 22, y or app.ch * 10, button=3)
            finally:
                if shift:
                    app.x("keyup", "Shift_L")
            return wait_for(menus, "Menu contestuale aperto con clic destro")[-1]

        def choose(key):
            app.key(key)
            wait_for(lambda: not menus(), "Menu contestuale chiuso")

        def split_button(menu, column):
            geometry = dict(line.split("=", 1) for line in app.x("getwindowgeometry", "--shell", menu).decode().splitlines())
            app.click(int(geometry["X"]) + int(geometry["WIDTH"]) * (2 * column + 1) // 4,
                      int(geometry["Y"]) + 24)
            wait_for(lambda: not menus(), "Pulsante di divisione chiude il menu")

        menu = popup()
        geometry = {key: int(value) for key, value in (line.split("=", 1) for line in
                    app.x("getwindowgeometry", "--shell", menu).decode().splitlines())}
        screenshot = ImageGrab.grab(xdisplay=os.environ["DISPLAY"])
        screenshot.save(base / "icone-popup-toolbar.png")

        def glyph_mask(image):
            mask = Image.new("1", image.size)
            background = image.convert("RGB").getpixel((0, 0))
            threshold = sum(abs(c - fg) for c, fg in zip(background, (229, 238, 244))) / 4
            mask.putdata([sum(abs(c - bg) for c, bg in zip(pixel, background)) > threshold
                          for pixel in image.convert("RGB").getdata()])
            assert mask.getbbox(), "Simbolo della toolbar presente nel popup"
            return mask.crop(mask.getbbox())

        for column, action in enumerate(("vertical", "horizontal")):
            x = app.toolbar_x(action)
            toolbar = glyph_mask(screenshot.crop((x - app.cw * 2, 0, x + app.cw * 2, app.ch * 2)))
            left = geometry["X"] + column * geometry["WIDTH"] // 2
            right = geometry["X"] + (column + 1) * geometry["WIDTH"] // 2
            popup_icon = glyph_mask(screenshot.crop((left + 18, geometry["Y"] + 18, right - 18, geometry["Y"] + 38)))
            assert max(abs(a - b) for a, b in zip(toolbar.size, popup_icon.size)) <= 1, f"Scala dell'icona {action}"
            toolbar = toolbar.resize((32, 32), Image.Resampling.NEAREST)
            popup_icon = popup_icon.resize((32, 32), Image.Resampling.NEAREST)
            overlap = sum(ImageChops.logical_and(toolbar, popup_icon).getdata())
            area = sum(ImageChops.logical_or(toolbar, popup_icon).getdata())
            assert overlap / area >= 0.7, f"Stesso simbolo {action} nel popup e nella toolbar"

        app.key("c")
        sleep(0.15)
        assert menus(), "Copia disabilitato senza selezione"
        choose("Escape")
        popup()
        app.click(app.cw * 2, app.ch * 5)
        wait_for(lambda: not menus(), "Clic esterno chiude il menu")
        app.send("clear; echo INIZIO-MENU; for i in {1..80}; do echo menu-$i; done; echo FINE-MENU\r", pane)
        wait_for(lambda: "FINE-MENU" in app.contents(pane).splitlines(), "Cronologia per Seleziona tutto")
        popup()
        choose("s")
        wait_for(lambda: "INIZIO-MENU" in (selection := app.remote(
            "get-text", f"--match=id:{pane}", "--extent=selection")) and "FINE-MENU" in selection,
            "Seleziona tutto include la cronologia")
        popup()
        choose("c")
        wait_for(lambda: "INIZIO-MENU" in (copied := command(
            "xclip", "-o", "-selection", "clipboard").decode()) and "FINE-MENU" in copied,
            "Copia tutta la selezione negli appunti X11")

        app.toolbar("vertical")
        app.pane_count(2)
        other = app.active_pane()["id"]
        pids = pane_pids(app.active_tab())
        app.send("printf 'MENU-%s\\n' ", pane)
        subprocess.run(("xclip", "-silent", "-selection", "clipboard"), input=b"INCOLLATO", check=True,
                       timeout=5, stderr=subprocess.DEVNULL)
        popup(app.cw * 5)
        choose("i")
        wait_for(lambda: app.active_pane()["id"] == pane, "Menu nel pannello cliccato")
        wait_for(lambda: "INCOLLATO" in app.contents(pane), "Incolla prima di premere Invio")
        app.key("Return")
        wait_for(lambda: "MENU-INCOLLATO" in app.contents(pane).splitlines(), "Incolla nel pannello cliccato")
        assert "MENU-INCOLLATO" not in app.contents(other)
        assert pane_pids(app.active_tab()) == pids, "PTY conservate dal popup"

        directory = base / "cartella destra"
        directory.mkdir()
        app.send("cd -- " + shlex.quote(str(directory)) + "\r", other)
        wait_for(lambda: any(p["id"] == other and p["cwd"] == str(directory)
                             for p in app.active_tab()["windows"]), "Cartella del pannello destro")
        before = {p["id"]: p for p in app.active_tab()["windows"]}
        split_button(popup(app.cw * 5), 0)
        vertical = app.pane_count(3)
        after = {p["id"]: p for p in vertical["windows"]}
        assert after[pane]["columns"] < before[pane]["columns"], "Divisione verticale del pannello cliccato"
        assert after[pane]["lines"] == before[pane]["lines"]
        assert after[other]["columns"] == before[other]["columns"], "Pannello destro conservato"
        assert app.active_pane()["cwd"] == before[pane]["cwd"], "Nuovo pannello nella cartella di origine"
        assert pids.items() <= pane_pids(vertical).items(), "PTY conservate dopo divisione verticale"

        pids = pane_pids(vertical)
        split_button(popup(app.size()[0] - app.cw * 5), 1)
        horizontal = app.pane_count(4)
        after = {p["id"]: p for p in horizontal["windows"]}
        assert after[other]["lines"] < before[other]["lines"], "Divisione orizzontale del pannello cliccato"
        assert after[other]["columns"] == before[other]["columns"]
        assert app.active_pane()["cwd"] == str(directory), "Divisione nella cartella del pannello destro"
        assert pids.items() <= pane_pids(horizontal).items(), "PTY conservate dopo divisione orizzontale"

        # A TUI keeps the ordinary right button; Shift exposes the terminal menu.
        app.send("python3 -c 'import time; print(chr(27) + \"[?1000hMOUSE-PRONTO\", flush=True); time.sleep(20)'\r", pane)
        wait_for(lambda: "MOUSE-PRONTO" in app.contents(pane).splitlines(), "Mouse catturato dalla TUI")
        app.click(app.cw * 5, app.ch * 10, button=3)
        sleep(0.2)
        assert not menus(), "Il clic destro resta alla TUI"
        popup(app.cw * 5, shift=True)
        choose("Escape")
        app.key("ctrl+c")
        app.send("python3 -c 'print(chr(27) + \"[?1000l\", end=\"\")'\r", pane)
        print("OK menu contestuale: copia, incolla, cronologia, due pulsanti di divisione, cwd, PTY e mouse TUI")


def check_gui(base):
    check_context_menu(base / "menu-contestuale")
    check_close_buttons(base / "chiusura")
    directory = base / "cartella con spazi"
    directory.mkdir()
    with App(base, str(directory)) as app:
        first = app.active_pane()
        assert first["cwd"] == str(directory)
        with app.shot("toolbar") as img:
            center = img.width // 2
            assert len(img.crop((center - 70, 0, center + 70, app.ch * 2)).getcolors(10_000)) > 10, "Titolo al centro"
            title = img.crop((app.cw * 26, 0, img.width - app.cw * 22, app.ch * 2)).convert("RGB")
            background = Image.new("RGB", title.size, title.getpixel((0, 0)))
            bounds = ImageChops.difference(title, background).getbbox()
            assert bounds and bounds[3] - bounds[1] < app.ch, "Titolo e percorso a dimensione normale"
            for action in ("sidebar", "vertical", "horizontal", "menu", "close-os"):
                x = app.toolbar_x(action)
                for top in (0, app.ch):
                    assert len(img.crop((x - app.cw, top, x + app.cw, top + app.ch)).getcolors(10_000)) > 5, action
            for action in ("minimize", "maximize"):
                x = app.toolbar_x(action)
                pixels = img.crop((x - app.cw, 0, x + app.cw, app.ch * 2)).getdata()
                assert any(min(pixel[:3]) > 140 for pixel in pixels), action
        app.x("mousemove", "--window", app.wid, app.toolbar_x("vertical"), app.ch)
        sleep(0.6)
        with app.shot("toolbar-tooltip") as tooltip, Image.open(base / "toolbar.png") as idle:
            middle = (app.cw * 26, 0, idle.width - app.cw * 22, app.ch * 2)
            assert tooltip.crop(middle).tobytes() != idle.crop(middle).tobytes(), "Tooltip al centro"

        normal_size = app.size()
        app.x("windowsize", "--sync", app.wid, 300, normal_size[1])
        app.toolbar_menu("Escape")
        app.pane_count(1)
        app.x("windowsize", "--sync", app.wid, *normal_size)
        wait_for(lambda: app.active_pane()["columns"] == first["columns"], "Toolbar riallargata")

        app.toolbar("vertical")
        pair = app.pane_count(2)
        assert len({p["lines"] for p in pair["windows"]}) == 1
        before = [p["columns"] for p in pair["windows"]]
        width, height = app.size()
        app.drag(width // 2, height // 2, width // 2 + 100, height // 2)
        wait_for(lambda: [p["columns"] for p in app.active_tab()["windows"]] != before, "Drag del separatore")
        print("OK avvio in directory, icone, split verticale e resize col mouse")

        app.toolbar("horizontal")
        triple = app.pane_count(3)
        assert len({p["lines"] for p in triple["windows"]}) > 1
        app.toolbar_menu("n")
        four = app.pane_count(4)
        pids = pane_pids(four)

        grid = app.layout("g", "grid")
        assert len(grid["windows"]) == 4
        assert max(p["lines"] for p in grid["windows"]) - min(p["lines"] for p in grid["windows"]) <= 1
        assert max(p["columns"] for p in grid["windows"]) - min(p["columns"] for p in grid["windows"]) <= 1
        horizontal = app.layout("a", "horizontal")
        assert len({p["lines"] for p in horizontal["windows"]}) == 1
        vertical = app.layout("v", "vertical")
        assert len({p["columns"] for p in vertical["windows"]}) == 1
        app.key("ctrl+shift+F11")
        wait_for(lambda: app.active_tab()["layout"] == "stack", "Massimizzazione del pannello")
        app.key("ctrl+shift+F11")
        wait_for(lambda: app.active_tab()["layout"] == "vertical", "Ripristino dopo zoom")
        splits = app.layout("s", "splits")
        assert pane_pids(splits) == pids
        baseline_dimensions = [(p["columns"], p["lines"]) for p in splits["windows"]]
        print("OK griglia 2×2, affiancati, sovrapposti e zoom con le stesse PTY")

        original = neighbors(splits)
        app.key("ctrl+shift+f")
        moved = wait_for(
            lambda: (t := app.active_tab()) and neighbors(t) != original and t,
            "Spostamento nativo del pannello",
        )
        assert pane_pids(moved) == pids
        # A second movement in the opposite direction returns the same topology.
        app.key("ctrl+shift+b")
        wait_for(lambda: neighbors(app.active_tab()) == original, "Riordino inverso del pannello")

        app.toolbar("tab")
        wait_for(lambda: len(app.tabs()) == 2, "Nuova scheda")
        app.key("ctrl+alt+shift+t")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Editor del nome della scheda")
        app.key("ctrl+u")
        app.type("Lavoro")
        app.key("Return")
        wait_for(lambda: app.active_tab()["title"] == "Lavoro", "Rinomina scheda")
        second = app.active_pane()["id"]

        app.toolbar("sidebar")
        wait_for(lambda: app.preferences.is_file() and json.loads(app.preferences.read_text())["sidebar"], "Sidebar visibile")
        app.click(app.cw * 3, app.ch * 6)
        wait_for(lambda: app.active_tab()["id"] != 2, "Cambio sessione dalla sidebar")
        app.key("ctrl+shift+Right")
        wait_for(lambda: app.active_tab()["title"] == "Lavoro", "Cambio rapido di scheda")
        app.toolbar("sidebar")
        wait_for(lambda: not json.loads(app.preferences.read_text())["sidebar"], "Sidebar nascosta")
        print("OK spostamento pannelli, schede, rinomina e selezione dalla sidebar")

        columns = app.active_pane()["columns"]
        app.toolbar_menu("p")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Menu Preferenze")
        app.key("a")
        wait_for(lambda: (t := app.active_tab()) and len(t["windows"]) == 1 and
                 t["windows"][0]["columns"] < columns, "Aumento carattere dalle Preferenze")
        app.measure_cells()
        app.toolbar_menu("p")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Menu per il ripristino del carattere")
        app.key("r")
        wait_for(lambda: (t := app.active_tab()) and len(t["windows"]) == 1 and
                 t["windows"][0]["columns"] == columns, "Ripristino carattere dalle Preferenze")
        app.measure_cells()
        app.toolbar_menu("p")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Menu per il ripristino del layout")
        app.key("l")
        wait_for(lambda: not json.loads(app.preferences.read_text())["restore"], "Disabilita ripristino")
        app.toolbar_menu("p")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Menu Preferenze riaperto")
        app.key("l")
        wait_for(lambda: json.loads(app.preferences.read_text())["restore"], "Riabilita ripristino")

        app.type("cd -- " + shlex.quote(str(base)))
        app.key("Return")
        wait_for(lambda: app.active_pane()["cwd"] == str(base), "Input reale da tastiera e cwd")
        app.type("printf 'PASTE-%s\\n' ")
        subprocess.run(("xclip", "-silent", "-selection", "clipboard"), input=b"VERIFICATO", check=True, timeout=5, stderr=subprocess.DEVNULL)
        app.key("ctrl+shift+v", "Return")
        wait_for(lambda: "PASTE-VERIFICATO" in app.contents(second), "Incolla dalla clipboard X11")
        app.send("clear; printf '\\nCOPY-VERIFICATO\\n'\r")
        wait_for(lambda: "COPY-VERIFICATO" in app.contents(second).splitlines(), "Riga pronta da selezionare")
        with app.shot("prima-di-copia"):
            pass
        # With padding of 5 pt, the string begins in the second visible terminal row.
        app.drag(app.cw, app.ch * 6, app.cw * 18, app.ch * 6)
        selection = app.remote("get-text", "--extent=selection")
        assert "COPY-VERIFICATO" in selection, repr(selection)
        app.key("ctrl+shift+c")
        assert b"COPY-VERIFICATO" in command("xclip", "-o", "-selection", "clipboard")
        app.toolbar_menu("s")
        saved = wait_for(lambda: app.saved.is_file() and json.loads(app.saved.read_text()), "Layout scritto")
        assert len(saved["tabs"]) == 2 and saved["tabs"][1]["name"] == "Lavoro"
        app.toolbar("vertical")
        app.pane_count(2)
        width, _ = app.size()
        app.click(*app.close_mark(3, width // 2, width))
        app.pane_count(1)
        assert len(app.tabs()) == 2
        app.toolbar("vertical")
        app.pane_count(2)
        app.click(*app.close_mark(2, 0, width))
        wait_for(lambda: len(app.tabs()) == 1, "Chiusura della scheda con due pannelli")
        print("OK preferenze, input, clipboard X11, salvataggio e chiusura")

    with App(base) as app:
        tabs = app.tabs()
        assert len(tabs) == 2 and tabs[1]["title"] == "Lavoro" and tabs[1]["is_active"]
        assert [(p["columns"], p["lines"]) for p in tabs[0]["windows"]] == baseline_dimensions
        assert app.active_pane()["cwd"] == str(base)
        assert not set(pane_pids(tabs[0]).values()) & set(pids.values())
        assert "COPY-VERIFICATO" not in app.contents(app.active_pane()["id"], history=True)

    if shutil.which("fish"):
        with App(base, "--fresh", str(directory), shell="fish --no-config") as app:
            pane = app.active_pane()
            assert pane["cwd"] == str(directory)
            wait_for(lambda: "fish" in app.active_pane()["cmdline"][0], "Avvio di fish")
            app.type("printf 'FISH-%s\\n' funzionante")
            app.key("Return")
            wait_for(lambda: "FISH-funzionante" in app.contents(pane["id"]).splitlines(), "Esecuzione in fish")
    print("OK riapertura con layout, proporzioni e cwd, nuove shell e --fresh")
    check_drag(base)
    check_config(base)
    check_window_controls(base / "gestore-finestre")


def check_close_buttons(base):
    with App(base, "--fresh") as app:
        hints = command("xprop", "-id", app.wid, "_MOTIF_WM_HINTS").decode().partition("=")[2].split(",")
        assert len(hints) >= 3 and int(hints[2], 0) == 0, "Finestra senza decorazioni X11"
        app.remote("set-tab-title", "Alpha")
        app.toolbar("tab")
        wait_for(lambda: len(app.tabs()) == 2, "Seconda scheda per la prova di chiusura")
        app.remote("set-tab-title", "Beta")
        second_tab = app.active_tab()["id"]
        app.toolbar("vertical")
        app.pane_count(2)
        columns = app.active_pane()["columns"]
        app.toolbar_menu("p")
        app.pane_count(3)
        app.key("a")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2 and app.active_pane()["columns"] < columns,
                 "Test delle X dopo l'aumento del carattere")
        app.measure_cells()
        active = app.active_pane()

        for row, limit in ((2, app.cw * 15), (3, app.size()[0] // 2)):
            x, y = app.close_mark(row, 0, limit)
            app.x("mousemove", "--window", app.wid, x, y, "mousedown", 1,
                  "mousemove", "--window", app.wid, app.cw, app.ch * 5, "mouseup", 1)
            assert len(app.tabs()) == (2 if row == 2 else 1)
            assert len(app.active_tab()["windows"]) == 2
            app.click(x, y)
            if row == 2:
                wait_for(lambda: [tab["id"] for tab in app.tabs()] == [second_tab], "X sulla scheda inattiva")
            else:
                pane = app.pane_count(1)["windows"][0]
                assert (pane["id"], pane["pid"]) == (active["id"], active["pid"]), "X sul pannello inattivo"

        app.toolbar("close-os")
        wait_for(lambda: app.process.poll() is not None, "X all’estrema destra chiude la finestra")
    print("OK decorazioni rimosse e chiusura mirata di finestra, scheda e pannello")


def check_window_controls(base):
    marco = shutil.which("marco")
    if not marco:
        print("Verifica di massimizzazione, ripristino e minimizzazione saltata: Marco assente")
        return
    base.mkdir()
    env = {**os.environ, "GSETTINGS_BACKEND": "memory", "NO_AT_BRIDGE": "1"}
    with (base / "marco.log").open("wb") as log:
        wm = subprocess.Popen((marco, "--no-composite"), env=env, stdout=log, stderr=log)
        try:
            wait_for(lambda: b"_NET_SUPPORTING_WM_CHECK(WINDOW)" in command("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"),
                     "Marco su Xvfb")
            with App(base, "--fresh") as app:
                app.toolbar("vertical")
                pids = pane_pids(app.pane_count(2))
                initial = app.size()
                columns = app.active_pane()["columns"]

                def state():
                    atoms = command("xprop", "-id", app.wid, "_NET_WM_STATE").partition(b" = ")[2]
                    return set(atoms.strip().split(b", "))

                axes = {b"_NET_WM_STATE_MAXIMIZED_VERT", b"_NET_WM_STATE_MAXIMIZED_HORZ"}
                app.toolbar("maximize")
                wait_for(lambda: axes <= state() and app.size()[0] > initial[0] and app.active_pane()["columns"] > columns,
                         "Massimizza la finestra da toolbar")
                app.toolbar("maximize")
                wait_for(lambda: axes.isdisjoint(state()) and app.size() == initial and app.active_pane()["columns"] == columns,
                         "Il secondo clic ripristina le dimensioni")
                resized = (initial[0] - 120, initial[1] - 80)
                app.x("windowsize", "--sync", app.wid, *resized)
                assert app.size() == resized, "La finestra ripristinata è ridimensionabile"
                wait_for(lambda: app.active_pane()["columns"] < columns, "Terminale ridimensionato")
                app.toolbar("minimize")
                hidden = b"_NET_WM_STATE_HIDDEN"
                wait_for(lambda: hidden in state(), "Minimizza la finestra da toolbar")
                app.x("windowactivate", "--sync", app.wid)
                wait_for(lambda: hidden not in state(), "Ripristino dal gestore finestre")
                assert pane_pids(app.pane_count(2)) == pids
                app.toolbar_menu("Escape")
                app.pane_count(2)
        finally:
            wm.terminate()
            wm.wait(timeout=5)
    print("OK ordine dei pulsanti, massimizzazione, ripristino, ridimensionamento e minimizzazione con Marco")


def check_drag(base):
    with App(base, "--fresh", str(base)) as app:
        app.remote("set-tab-title", "Alpha")
        app.toolbar("vertical")
        pair = app.pane_count(2)
        first_tab = pair["id"]
        source = pair["windows"][0]
        app.toolbar("tab")
        wait_for(lambda: len(app.tabs()) == 2, "Seconda scheda per il drag")
        app.remote("set-tab-title", "Beta")
        second_tab = app.active_tab()["id"]
        app.key("ctrl+shift+Left")
        wait_for(lambda: app.active_tab()["id"] == first_tab, "Scheda di partenza per il drag")

        tab_row = app.ch * 2 + app.ch // 2
        app.drag(app.cw * 6, app.ch * 3 + app.ch // 2, app.cw * 18, tab_row)
        wait_for(lambda: any(t["id"] == second_tab and pane_pids(t).get(source["id"]) == source["pid"]
                             for t in app.tabs()), "Trasferimento del pannello tramite drag")
        app.drag(app.cw * 18, tab_row, app.cw // 2, tab_row)
        wait_for(lambda: [t["id"] for t in app.tabs()] == [second_tab, first_tab], "Riordino schede tramite drag")
    print("OK trascinamento di un pannello tra schede e riordino delle schede")



def check_config(base):
    with App(base, "--fresh") as app:
        conf = app.saved.with_name("kitty.conf")
        conf.write_text(conf.read_text() + "font_size 12.0\neditor /usr/bin/nano\n")
        columns = app.active_pane()["columns"]
        app.toolbar_menu("p")
        wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Menu per la ricarica")
        app.key("n")
        wait_for(lambda: (t := app.active_tab()) and len(t["windows"]) == 1 and
                 t["windows"][0]["columns"] < columns, "Ricarica della configurazione")
        app.measure_cells()

        if Path("/usr/bin/nano").is_file():
            app.toolbar_menu("p")
            wait_for(lambda: len(app.active_tab()["windows"]) == 2, "Menu per l’editor")
            app.key("c")

            def editor_window():
                for window in json.loads(app.remote("ls")):
                    for tab in window["tabs"]:
                        for pane in tab["windows"]:
                            if pane["cmdline"][0] == "/usr/bin/nano" and str(conf) in pane["cmdline"]:
                                return pane["id"]
                return None

            editor_id = wait_for(editor_window, "Editor reale sulla configurazione utente")
            app.remote("send-text", f"--match=id:{editor_id}", "\x18")
            wait_for(lambda: not editor_window(), "Chiusura dell'editor")
    print("OK ricarica della configurazione e apertura dell’editor se disponibile")

def fixture(path, color):
    image = Image.new("RGB", (84, 48), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 9, 28, 25), fill=(255, 255, 255))
    image.save(path, quality=96)


def image_colors(img):
    red = green = 0
    for r, g, b in img.convert("RGB").getdata():
        red += r > 220 and g < 55 and b < 60
        green += g > 210 and r < 60 and b < 70
    return red, green


def check_images(base):
    png = base / "immagine.png"
    jpeg = base / "immagine.jpg"
    fixture(png, (244, 20, 25))
    fixture(jpeg, (16, 234, 31))
    with App(base, "--fresh", str(base)) as app:
        pane = app.active_pane()
        window_id = pane["id"]
        app.send(f"clear; kitten icat --align left {shlex.quote(png.name)}; kitten icat --align left {shlex.quote(jpeg.name)}; echo IMMAGINI-PRONTE\r")
        wait_for(lambda: "IMMAGINI-PRONTE" in app.contents(window_id).splitlines(), "Esecuzione di kitten icat")

        def pixels(stage):
            with app.shot(stage, window_id) as img:
                return min(image_colors(img)) > 350

        wait_for(lambda: pixels("png-e-jpeg"), "Pixel PNG e JPEG")
        app.x("windowsize", "--sync", app.wid, 1090, 730)
        wait_for(lambda: pixels("dopo-resize"), "Pixel dopo il resize della finestra")
        app.toolbar("vertical")
        app.pane_count(2)
        app.layout("g", "grid")
        wait_for(lambda: pixels("dopo-layout"), "Immagini conservate durante split e cambio layout")
        app.remote("set-tab-title", "PNG e JPEG")
        app.toolbar("tab")
        wait_for(lambda: len(app.tabs()) == 2, "Scheda sopra la scheda immagini")
        second = app.active_pane()["id"]
        app.remote("set-tab-title", "Seconda scheda")
        app.send("clear; kitten icat --align left immagine.jpg; echo SECONDA-SCHEDA\r", second)
        wait_for(lambda: "SECONDA-SCHEDA" in app.contents(second).splitlines(), "Immagine seconda scheda")
        active = app.active_tab()["id"]
        processes = [pane_pids(tab) for tab in app.tabs()]
        app.toolbar("sidebar")
        wait_for(lambda: app.preferences.is_file(), "Sidebar delle immagini")

        def previews():
            with app.shot("miniature-schede") as img:
                first = img.crop((0, app.ch * 8, app.cw * 29, app.ch * 14))
                second = img.crop((0, app.ch * 18, app.cw * 29, app.ch * 24))
                return min(image_colors(first)) > 12 and image_colors(second)[1] > 12 and image_colors(second)[0] < 10

        wait_for(previews, "Due miniature distinte, inclusa la scheda inattiva")
        assert app.active_tab()["id"] == active
        assert [pane_pids(tab) for tab in app.tabs()] == processes
        app.send("kitten icat --clear; clear; kitten icat --align left immagine.png; echo AGGIORNATA\r", second)
        wait_for(lambda: "AGGIORNATA" in app.contents(second).splitlines(), "Contenuto cambiato")
        app.click(app.cw * 6, app.ch * 4 + app.ch // 2)

        def refreshed():
            with app.shot("miniatura-aggiornata") as img:
                red, green = image_colors(img.crop((0, app.ch * 18, app.cw * 29, app.ch * 24)))
                return red > 12 and green < 10

        wait_for(refreshed, "Ricarica delle miniature con nuovi pixel")
        app.click(app.cw * 10, app.ch * 9)
        wait_for(lambda: app.active_tab()["id"] != active, "Selezione dalla miniatura")
        app.toolbar("sidebar")
        wait_for(lambda: pixels("dopo-scheda"), "Immagini conservate dopo il cambio scheda")

        app.send("for i in {1..40}; do echo riga-$i; done\r", window_id)
        wait_for(lambda: "riga-40" in app.contents(window_id), "Riempimento scrollback")
        assert not pixels("prima-di-scroll")
        app.x("mousemove", "--window", app.wid, app.cw * 18, app.ch * 8, "click", "--repeat", 14, 4)
        wait_for(lambda: pixels("dopo-scroll"), "Immagini recuperate nello scrollback con la rotellina")
        for count in (3, 4):
            app.toolbar("tab")
            wait_for(lambda: len(app.tabs()) == count, f"Scheda {count} per lo scroll")
        last_tab = app.active_tab()["id"]
        app.key("ctrl+shift+Left")
        app.toolbar("sidebar")
        wait_for(lambda: json.loads(app.preferences.read_text())["sidebar"], "Miniature delle quattro schede")
        app.click(app.cw * 10, app.ch * 9, button=5)
        app.click(app.cw * 10, app.ch * 29)
        wait_for(lambda: app.active_tab()["id"] == last_tab, "Selezione della quarta miniatura dopo la rotellina")
        print("OK PNG, JPEG, resize, split, griglia, scroll e miniature reali delle schede con aggiornamento")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    for name, check in (("gui", check_gui), ("images", check_images)):
        if mode not in (name, "all"):
            continue
        base = Path(mkdtemp(prefix=f"{name}-", dir=ROOT / ".build"))
        try:
            check(base)
        finally:
            print(f"Log e screenshot: {base}")
