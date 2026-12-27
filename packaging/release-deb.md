# Kitilix v0.2.0 Italiano — pacchetti DEB

Stessa interfaccia italiana della release v0.2.0, con pacchetti nativi separati per la distribuzione e l'architettura.

| Sistema di destinazione | PC Intel/AMD a 64 bit | ARM a 64 bit |
| --- | --- | --- |
| Ubuntu 24.04 LTS / Linux Mint 22.x (base Noble) | `kitilix_0.2.0-1.ubuntu24.04_amd64.deb` | `kitilix_0.2.0-1.ubuntu24.04_arm64.deb` |
| Debian 13 (Trixie) | `kitilix_0.2.0-1.debian13_amd64.deb` | `kitilix_0.2.0-1.debian13_arm64.deb` |

Scaricare il pacchetto della propria distribuzione e installarlo con:

```bash
sudo apt install ./kitilix_0.2.0-1.ubuntu24.04_amd64.deb
kitilix
```

Per rimuoverlo: `sudo apt remove kitilix`. Controllare i download con `sha256sum -c SHA256SUMS` dopo aver scaricato tutti e quattro i DEB.

Serve X11 con OpenGL. I pacchetti usano Python e le librerie della distribuzione, installano il comando e la voce di menu, e preservano le preferenze personali in `~/.config/kitilix/`. Non modificano l'installazione di Kitty della distribuzione.

Tutti e quattro i pacchetti hanno superato la compilazione, l'installazione in ambienti puliti, la suite X11 con rendering software e la disinstallazione. Mint 22.x è derivato dalla stessa base Ubuntu; non è stato collaudato direttamente su Mint o su GPU fisiche. Debian 12, versioni precedenti di Ubuntu e ARM a 32 bit non sono inclusi.
