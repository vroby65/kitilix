# SPDX-License-Identifier: GPL-3.0-only
"""Native X11 context menu, isolated from Kitty's OpenGL event loop."""
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk


def main():
    GLib.set_prgname("kitilix-menu")
    GLib.set_application_name("Kitilix")
    menu = Gtk.Menu()

    def activate(_item, action):
        print(action, flush=True)

    buttons = Gtk.CssProvider()
    buttons.load_from_data(
        b"menu { padding: 8px 12px; }"
        b".split { padding: 7px; margin: 4px 0; border: 1px solid alpha(currentColor, 0.25); border-radius: 3px; }")
    menu.get_style_context().add_provider(buttons, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    for column, (icon, action, tip) in enumerate((
        (sys.argv[2], "vertical", "Dividi in verticale · pannelli affiancati"),
        (sys.argv[3], "horizontal", "Dividi in orizzontale · pannelli sovrapposti"),
    )):
        item = Gtk.MenuItem()
        width, height, pixels = icon.split(",", 2)
        bitmap = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(bytes.fromhex(pixels)), GdkPixbuf.Colorspace.RGB,
                                               True, 8, int(width), int(height), int(width) * 4)
        item.add(Gtk.Image.new_from_pixbuf(bitmap))
        item.set_tooltip_text(tip)
        item.get_accessible().set_name(tip)
        item.get_style_context().add_class("split")
        item.get_style_context().add_provider(buttons, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        item.connect("activate", activate, action)
        menu.attach(item, column, column + 1, 0, 1)

    for row, (label, action) in enumerate((("_Copia", "copy_to_clipboard"), ("_Incolla", "paste_from_clipboard"),
                                          ("_Seleziona tutto", "select_all")), 1):
        item = Gtk.MenuItem.new_with_mnemonic(label)
        item.set_sensitive(action != "copy_to_clipboard" or sys.argv[1] == "1")
        item.connect("activate", activate, action)
        menu.attach(item, 0, 2, row, row + 1)
    menu.connect("selection-done", lambda *_: Gtk.main_quit())
    menu.show_all()

    display = Gdk.Display.get_default()
    _, x, y = display.get_default_seat().get_pointer().get_position()
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = x, y, 1, 1
    event = Gdk.Event.new(Gdk.EventType.BUTTON_RELEASE)
    event.window = Gdk.get_default_root_window()
    event.button = 3
    event.time = Gdk.CURRENT_TIME
    event.set_device(display.get_default_seat().get_pointer())
    menu.popup_at_rect(event.window, rect, Gdk.Gravity.NORTH_WEST, Gdk.Gravity.NORTH_WEST, event)
    Gtk.main()


if __name__ == "__main__":
    main()
