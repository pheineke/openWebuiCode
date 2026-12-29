# EDU-KI Code

Desktop-App für KI-Chats mit mehreren Anbietern: Open WebUI (voreingestellt: EDU-KI-RLP, mit
[Anmeldung über die Hochschule oder persönlichem API-Schlüssel](#edu-ki-rlp-anmeldung-und-api-schlüssel)) und beliebige **OpenAI-kompatible APIs** (OpenAI, OpenRouter, die DeepSeek-API, Ollama,
LM Studio, andere Open-WebUI-Instanzen). Du meldest dich bei einem oder mehreren
Anbietern an und wählst im Chat aus allen verfügbaren Modellen.

Chat mit Modellauswahl, dazu ein Agent, der in einem Projektordner Dateien lesen und ändern und Befehle
ausführen kann (jeweils mit Rückfrage), mit Datei-Ansicht, HTML-Vorschau und Terminal. Zusätzlich ein lokaler
OpenAI-kompatibler Proxy, den z. B. [opencode](https://opencode.ai) nutzen kann.

Inoffiziell: kein Angebot der Hochschulen. Die Nutzungsbedingungen des Dienstes gelten weiter.

## So sieht es aus

![Rückfrage: der Agent will index.html schreiben, mit Erlauben, Immer erlauben und Ablehnen](docs/screenshots/approval.png)

Bevor der Agent eine Datei schreibt oder einen Befehl ausführt, zeigt er den Inhalt und fragt nach.

![Ergebnis: Erstellt index.html mit +53 −0 und die Antwort des Modells](docs/screenshots/result.png)

Nach der Freigabe steht die Änderung als Zeile im Chat (`+53 −0` = hinzugefügte/entfernte Zeilen). Ein Klick
öffnet die Datei rechts im Datei-Bereich.

## Voraussetzungen

- Linux mit Python 3 (getestet mit 3.14; ab 3.10 sollte es reichen)
- Für das App-Fenster: GTK 4, libadwaita, WebKitGTK 6 und PyGObject.
  - Fedora 43 (diese Pakete sind dort installiert): `sudo dnf install python3-gobject gtk4 libadwaita webkitgtk6.0`
  - Debian/Ubuntu (ab 24.04): `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-webkit-6.0`
  - Arch: `sudo pacman -S python-gobject gtk4 libadwaita webkitgtk-6.0`
  - NixOS / Nix: nichts davon nötig, siehe [Mit Nix](#mit-nix-nixos-oder-nix-auf-einer-anderen-distribution)

  PyGObject kommt aus den Systempaketen, darum muss `python3` die System-Python sein (nicht pyenv, conda
  o. ä.), sonst sieht die `.venv` es nicht. Fehlt etwas davon, öffnet die App stattdessen ein Chromium-Fenster
  (dafür `chromium`/`google-chrome` oder `.venv/bin/playwright install chromium`) und schreibt in die Konsole,
  was fehlt.
- Für die [Abschottung](#abschottung) der Befehle des Modells: `bubblewrap`, für Internet darin `passt`.
  Fedora: beide installiert; Debian/Ubuntu: `sudo apt install bubblewrap passt`; Arch: `sudo pacman -S bubblewrap passt`;
  NixOS: `bubblewrap` und `passt` in `environment.systemPackages`.
  Ohne bubblewrap laufen Befehle nicht abgeschottet, und die App fragt vor jedem einzelnen. Dasselbe, wenn
  bubblewrap zwar da ist, aber hier nicht startet; warum, steht dann im Menü neben „Auto“.
- Für den eingebauten Browser ([MCP-Werkzeug](#benutzen) Playwright): Node.js mit `npx`.

## Einrichten

```bash
git clone git@github.com:pheineke/openWebuiCode.git
cd openWebuiCode
./install.sh
```

`install.sh` richtet alles ein (wie `start.sh`, siehe unten) und legt **EDU-KI Code** mit Symbol ins App-Menü;
von dort startet die App wie jede andere. Die App läuft aus diesem Ordner, also den Ordner nicht löschen;
nach dem Verschieben `./install.sh` noch einmal ausführen. `./install.sh --uninstall` nimmt den Eintrag wieder
heraus (Ordner und Daten bleiben). Ohne Menü-Eintrag geht es auch nur mit `./start.sh`.

`start.sh` legt beim ersten Start die `.venv` an (mit `--system-site-packages`, damit PyGObject sichtbar ist),
installiert die Requirements und startet die App. Es repariert eine `.venv` ohne pip oder ohne
`--system-site-packages` und installiert neu, wenn sich `requirements.txt` oder die Python-Version ändert.
Von Hand geht das so:

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
```

### Mit Nix (NixOS oder Nix auf einer anderen Distribution)

Unter Nix sieht eine `.venv` PyGObject und GTK nicht. Dafür gibt es `flake.nix`: Es holt Python mit allen
Paketen, PyGObject, GTK 4, libadwaita, WebKitGTK 6 und Chromium aus nixpkgs, ohne `.venv` und ohne pip.
`./start.sh` nimmt diesen Weg von selbst unter NixOS und wenn `python3` aus Nix kommt (erzwingen mit
`EDU_KI_NIX=1`, abschalten mit `EDU_KI_NIX=0`). Direkt mit Nix:

```bash
nix run .                    # App-Fenster; Argumente nach --, z. B. nix run . -- --debug
nix run .#cli -- models      # Kommandozeile: serve, login, models, …
nix develop                  # Shell mit allen Abhängigkeiten, darin: python -m edu_ki_proxy app
```

Sind Flakes nicht eingeschaltet, `--extra-experimental-features 'nix-command flakes'` hinter `nix` setzen
(`start.sh` macht das selbst). `nix run .` sieht nur Dateien, die Git kennt: neue Dateien erst mit `git add`
hinzufügen.

## Starten

Aus dem App-Menü (nach `./install.sh`) oder im Terminal:

```bash
./start.sh                  # oder: .venv/bin/python -m edu_ki_proxy app
```

Argumente gehen an die App weiter, z. B. `./start.sh --debug` oder `./start.sh --port 8788`. Das Skript
funktioniert auch über einen Symlink, etwa `ln -s "$PWD/start.sh" ~/.local/bin/edu-ki-code`.

Beim ersten Start siehst du den Anmeldebildschirm mit allen eingerichteten Anbietern.

- **EDU-KI-RLP**: Anmeldung über die Hochschule (Shibboleth) im eigenen Formular der App; alternativ ein
  persönlicher API-Schlüssel, siehe [unten](#edu-ki-rlp-anmeldung-und-api-schlüssel).
- **Andere Open WebUI hinter Shibboleth**: Die App hat ein eigenes Anmeldeformular, ganz ohne Browser.
  Du wählst deine Hochschule, gibst Benutzername und Passwort ein, und die App spielt den Shibboleth-Ablauf
  selbst durch (Hochschule → SAML → Open WebUI). Benutzername und Passwort gehen nur an deine Hochschule; das
  Passwort wird nicht gespeichert. Fragt die Hochschule zwischendurch etwas (Freigabe deiner Daten an den Dienst,
  Nutzungsbedingungen, ein Einmalcode), zeigt die App diesen Schritt mit dem Text der Hochschule an und du
  entscheidest. Die Liste der Hochschulen kommt vom EDU-KI-Portal. **Stattdessen auf der Webseite der Hochschule
  anmelden** unter dem Formular nimmt den alten Weg über die Webseite im App-Fenster.
- **Open WebUI ohne Shibboleth** meldet sich auf seiner Webseite im App-Fenster an. Der Knopf **Chromium**
  daneben nimmt stattdessen ein Chromium-Fenster. Ab Open WebUI 0.14.2 gibt die Webseite ihre Anmeldung nicht
  mehr an Apps weiter; dann fragt die App nach einem API-Schlüssel.

Läuft eine Sitzung ab, meldet die App dich still neu an: nach einer Hochschul-Anmeldung über deine noch gültige
Sitzung bei der Hochschule (ohne Passwort, solange die Hochschule dich kennt, meist einige Stunden), sonst mit
dem gespeicherten Browserprofil. Klappt das nicht, steht der Anbieter als „Sitzung abgelaufen“ im
Anmeldebildschirm; Hochschule und Benutzername sind dann schon eingetragen. Abmelden: **Strg+,**
(Einstellungen) → **Abmelden** unten links (alle) oder → **Anbieter** → Abmelden (einer). Weitere Anbieter hinzufügen:
**Strg+,** → **Anbieter**.

### EDU-KI-RLP: Anmeldung und API-Schlüssel

Seit Open WebUI 0.14 (Dezember 2026) legt EDU-KI-RLP die Sitzung der Webseite in HTTP-only-Cookies ab;
Anmeldungen ohne Browser (Bearer-Token) nimmt der Dienst nicht mehr an. Die App meldet sich deshalb im
eigenen Formular über deine Hochschule an und verwendet danach die Browser-Sitzung wie die Webseite: alle
Modelle, die die Instanz listet – nicht nur die vier RARP-Modelle eines API-Schlüssels –, und deine Chats
bleiben in Open WebUI. Die kurze Sitzung wird automatisch über das Refresh-Cookie aufgefrischt; läuft auch
die ab, meldet sich die App still über die noch gültige Sitzung bei deiner Hochschule neu an (ohne Passwort,
bis die Hochschule dich wieder fragt).

Alternativ gibt es weiterhin einen persönlichen API-Schlüssel:

1. Im Browser bei [Open WebUI](https://chat-test.edu-ki-rlp.de/settings/profile) anmelden, **Einstellungen → Profil**,
   ganz unten **API-Schlüssel** anlegen. Er wird nur einmal vollständig angezeigt.
2. In der App bei EDU-KI-RLP auf **Anmelden** und unter dem Formular **Stattdessen einen API-Schlüssel verwenden**
   wählen.

Mit einem API-Schlüssel ([Hilfe des Dienstes](https://edu-ki-rlp.de/chat/owui/docs/de/), Stand Dezember 2026):

- Nur die Sprachmodelle der RARP gehen: `kolibri-1`, `gpt-oss-120b`, `deepseek-v4.1-flash`, `qwen3.8-flash-next`.
  GWDG- und kommerzielle Modelle (z. B. Claude) und Assistenten nicht. Kommen Modelle dazu: **Einstellungen →
  Anbieter → Modelle**.
- Chats speichert die App lokal. Frühere Chats bleiben in Open WebUI und sind dort im Browser zu sehen.
- Die Nutzung ist begrenzt; bei HTTP 400 oder 429 kurz warten.
- Das Angebot gilt vorläufig bis zum 28. Februar 2027. Der Schlüssel ist persönlich: nicht weitergeben.

## Benutzen

- **Ordner** (unter dem Eingabefeld, links): Arbeitsordner wählen; im Auswahlfenster legt **Neuer Ordner**
  einen an. Dann darf das Modell dort lesen, ändern und Befehle ausführen, [abgeschottet](#abschottung) im Ordner
  (Schild im Ordner-Chip; rot: nicht abgeschottet). Schreiben und Befehle fragen nach, außer du stellst rechts neben
  dem Modell „Auto“ ein. Im selben Menü, pro Chat: **Plan** (das Modell liest nur
  und schlägt einen Plan vor; **Umsetzen** darunter lässt es loslegen), **Auto mit Prüfung** (für Befehle ohne Abschottung: Das
  gewählte Modell prüft jeden vorher in einer eigenen Anfrage; was es für sicher hält, läuft, alles andere fragt mit
  Begründung nach, siehe [Abschottung](#abschottung)), **Full Auto** (keine Rückfrage mehr, auch nicht bei Befehlen
  ohne Abschottung; beim Einschalten musst du jedes Mal bestätigen, dass das Modell das System beschädigen kann),
  **Abschottung** (an; aus heißt: Befehle laufen mit deinen Rechten, bei Rückfrage und Auto wird jeder einzeln bestätigt)
  und **Internet für Befehle** (aus), z. B. für `pip install`.
- **Projektanweisungen**: Liegt im Arbeitsordner eine `AGENTS.md`, geht ihr Text mit jeder Nachricht mit (Chip über
  dem Eingabefeld: Klick zeigt ihn, × schaltet sie für den Chat aus). Gut für Aufbau, Befehle zum Starten und Testen
  und Konventionen. Gibt es keine, bietet **+** → **Projektanweisungen** an, sie vom Modell schreiben zu lassen.
  Vorsicht bei fremden Projekten: Der Text ist eine Anweisung an das Modell, schau ihn dir vorher an.
- **Lange Chats**: Nähert sich ein Chat der Grenze des Modells (bei EDU-KI und vielen anderen steht sie in der
  Modellliste; sonst lernt die App sie aus der Fehlermeldung), schickt die App ältere Werkzeug-Ausgaben gekürzt mit.
  Reicht das nicht, fasst das Modell den Verlauf vor deiner Frage zusammen; über der Frage steht dann **Verlauf bis
  hier für das Modell zusammengefasst** (Klick zeigt den Text). Im Chat selbst bleibt alles stehen. Spätestens ab
  etwa 120 000 Tokens kürzt sie auch bei Modellen, die mehr nehmen: Das spart Budget.
- **Weiterschreiben, während eine Antwort läuft**: Enter stellt die Nachricht über dem Eingabefeld an; sie geht hinaus,
  sobald die Antwort fertig ist. Ein Klick holt sie zurück, × verwirft sie. Nach Stopp oder einem Fehler wartet sie
  auf **Weiter senden**. Wartende Nachrichten sind nicht gespeichert und beim Schließen der App weg.
- **Benachrichtigungen**: Ist eine Antwort nach mehr als 10 Sekunden fertig oder wartet sie auf deine Freigabe, während
  du in einem anderen Fenster bist, meldet sich die App (nur mit dem Titel des Chats). Schalter: Einstellungen → **Chats**;
  im Chromium-Fenster dort erst einschalten.
- **Unter jeder Nachricht** (beim Darüberfahren): Kopieren; bei deinen Nachrichten **Bearbeiten**, bei Antworten
  **Neu generieren** mit dem gerade gewählten Modell. Beides legt eine neue Version an, mit ‹ › wechselst du
  zwischen den Versionen. **Löschen** gibt es bei der letzten
  Antwort (danach steht **Neu generieren** unter deiner Nachricht) und bei deiner letzten Nachricht (samt Antwort);
  andere Versionen bleiben. **Ab hier neuer Chat** setzt das Gespräch bis zu dieser Nachricht in einem neuen Chat
  fort (bei einer eigenen Nachricht steht sie dort im Eingabefeld); der alte Chat bleibt. Codeblöcke haben oben
  rechts einen Kopierknopf.
- **Rückgängig machen**: Hat eine Antwort Dateien im Ordner geändert, steht darunter, wie viele, mit **Rückgängig
  machen** (danach **Wiederherstellen**). Das gilt für geschriebene Dateien und für Befehle. Hast du oder eine
  spätere Antwort eine Datei seitdem geändert, fragt die App, bevor sie das überschreibt. Nicht gesichert sind
  `.git`, `node_modules`, virtuelle Umgebungen, Verknüpfungen, Dateien über 5 MB, Befehle in sehr großen Ordnern
  (über 10 000 Dateien oder 200 MB), SSH-Rechner und MCP-Server; das ersetzt kein Git. Die Kopien liegen 14 Tage
  unter `~/.config/edu-ki-proxy/undo/`, nur auf diesem Rechner.
- Das Modell lässt sich mitten im Chat wechseln, auch zu einem anderen Anbieter; der Chat bleibt dort
  gespeichert, wo er angelegt wurde.
- **Anhänge**: **+** im Eingabefeld → „Datei oder Bild anhängen“, Dateien ins Fenster ziehen oder einfügen
  (**Strg+V**, z. B. ein Screenshot). Bilder gehen als Bild an das Modell (größere werden auf 1600 px verkleinert); das braucht ein
  Modell mit Bildeingabe. Text- und Code-Dateien sowie PDF, Word (`.docx`),
  PowerPoint (`.pptx`) und OpenDocument (`.odt`, `.odp`) gehen als Text in die Nachricht. Gescannte PDFs ohne
  Textebene, Excel und alte `.doc`/`.ppt` gehen nicht; die App sagt dann, was stattdessen geht. Ein Klick auf
  einen Anhang zeigt, was das Modell davon bekommt.
- **Websuche**: Unter **+** für den Chat einschalten (Chip über dem Eingabefeld). Das Modell bekommt dann ein
  Werkzeug `web_search` und sucht selbst, wenn eine Antwort es braucht: mit eigener Suchanfrage, bei Bedarf mehrmals,
  nicht bei Fragen zum Chat selbst. Gesucht wird über Open WebUI (z. B. EDU-KI, dort mit you.com); an den Anbieter
  geht nur die Suchanfrage, nicht der Chat. Das Modell zitiert die Treffer mit [1], [2]; die Quellen stehen unter der
  Antwort, die Suchen als Karte darüber. Geht mit jedem Modell, das Werkzeuge nutzt (auch über den Prompt),
  braucht aber einen angemeldeten Open-WebUI-Anbieter mit Websuche. Beim ersten Einschalten zeigt die App den
  Datenschutzhinweis des Anbieters. Ist sie aus, weiß das Modell das und verweist auf den Schalter.
- **MCP-Werkzeuge**: Unter **+** → **MCP-Werkzeuge** schaltest du pro Chat Server nach dem Model Context Protocol
  ein (Chip über dem Eingabefeld); ihre Werkzeuge bekommt das Modell zusätzlich, auch ohne Arbeitsordner.
  Eingebaut ist **Playwright**, ein Browser ohne Fenster: Seiten öffnen, lesen, klicken, Formulare ausfüllen. Er
  braucht Node.js (`npx`; beim ersten Start lädt er `@playwright/mcp`) und nimmt dein Chromium/Chrome, sonst das
  von `.venv/bin/playwright install chromium`; jeder Start beginnt mit leerem Profil, ohne deine Anmeldungen.
  Eigene Server unter **Einstellungen → MCP-Server**: ein Programm (z. B. `npx -y …`, `uvx …`) mit
  Umgebungsvariablen oder eine Adresse (Streamable HTTP) mit Headern wie `Authorization: Bearer …`.
  Programme laufen [abgeschottet](#abschottung) in einem eigenen Ordner, mit Internet, aber ohne deine Dateien und
  ohne Zugang zu deinem Rechner; dann laufen ihre Aufrufe bei „Auto“ ohne Rückfrage. Braucht ein Server Dateien
  oder Programme außerhalb, schalte bei ihm die **Abschottung** aus: Dann wird jeder Aufruf bestätigt, auch bei
  „Auto“ (außer bei Full Auto). Server mit Adresse laufen beim Anbieter; ihre Aufrufe folgen dem Modus des Chats.
- **Infokarten**: Unter **+** (standardmäßig an, die Wahl gilt pro Chat und als Vorgabe für neue). Das Modell kann
  dann Übersichten, Vergleiche, Zeitleisten oder einfache Diagramme als Karte aus HTML und CSS zeigen; im Text ist
  das ein Codeblock mit der Sprache `card`. Die Karte läuft abgeschottet: ohne JavaScript, ohne Formulare und ohne
  Zugriff aufs Netz (auch Bilder und Schriften von außen werden blockiert), und sie übernimmt die Farben des Themes.
  Oben rechts auf der Karte: HTML anzeigen und kopieren.
- **Skills**: Unter **+** → **Skills** stehen deine eigenen Skills und die aus Open WebUI (z. B. EDU-KI:
  Arbeitsbereich → Skills). Eingeschaltet gelten sie für den Chat (als Chip über dem Eingabefeld, × schaltet aus):
  Ihr Text geht als Anweisung an das Modell, an jedes, auch an Ollama. Ein Klick auf den Chip zeigt den Text.
  Eigene Skills legst du in der Seitenleiste unter **Skills** an (oder **+** → Skills → **Skills verwalten…**): Name,
  Kurzbeschreibung, Anweisungen und Dateien (Markdown, Text, Code, PDF, Word, PowerPoint, OpenDocument, auch per
  Ziehen), deren Text als Kontext mitgeht. Die App speichert sie lokal unter `~/.config/edu-ki-proxy/skills/`
  (nur den Text der Dateien, nicht die Originale). Skills aus Open WebUI lassen sich dort nur ansehen.
- Oben rechts: **Terminal** und **Dateien** (Code mit Syntaxfarben, bei HTML per Auge-Symbol Vorschau).
- **Seitenleiste**: oben **Projekte** und **Skills** nebeneinander, darunter **Neuer Chat**. Die Lupe über der
  Chatliste durchsucht die Chats (**Strg+K**). Jeder Chat trägt rechts das Symbol des Anbieters, dessen
  Modell die meisten Antworten geschrieben hat (Einstellungen → Anbieter → **Symbol in der Chatliste**, z. B. das
  Favicon der Hochschule; sonst das der Seite, ohne eines der Name des Anbieters).
- **Projekte** (Seitenleiste, über den Chats): **+ Neues Projekt** legt ein Projekt mit Namen an, ohne Ordner; Chats kommen über
  **+ Neuer Chat hier** oder ⋯ → **In Projekt verschieben** hinein. Dazu erscheinen die Arbeitsordner, in denen Chats
  laufen, von selbst als Projekte (ein Chat in einem benannten Projekt steht nur dort). Benannte Projekte lassen sich
  über ⋯ umbenennen und löschen; die Chats bleiben dabei erhalten. Projekte speichert die App lokal, für alle Anbieter.
  Bei EDU-KI-Chats merkt sie sich Ordner und Projekt selbst, weil Open WebUIs Chatliste beides nicht enthält.
- **Seitenleiste**: **⋯** am Ende eines Chats (beim Darüberfahren) öffnet **Anpinnen** (oben unter „Angepinnt“),
  **Umbenennen** (auch per Doppelklick; Enter speichert, Esc bricht ab) und **Löschen**. Bei Open-WebUI-Chats gilt
  das auch in dessen Weboberfläche.
- **Export**: ⋯ → **Als Markdown exportieren** legt den sichtbaren Verlauf mit Modellen, Zeiten und Werkzeugaufrufen
  als `.md` in den Download-Ordner, z. B. um den Einsatz von KI in einer Arbeit zu belegen.
- **Chat-Titel**: Nach der ersten Antwort schreibt ein Modell einen kurzen Titel (statt der ersten Frage); im
  ⋯-Menü eines Chats fasst **Titel neu erzeugen** den ganzen Chat zusammen. Welches Modell das macht, steht unter
  Einstellungen → **Chats** → **Titel-Modell** (Standard: das Modell des Chats; „Aus“ lässt die Frage stehen).
- **Strg+K** durchsucht Chats; rechts steht, wann ein Chat zuletzt geändert wurde, und der Trichter neben dem Feld
  filtert nach Zeitraum (heute, 7 oder 30 Tage, dieses Jahr oder von–bis).
- **Strg+,** öffnet die Einstellungen (Darstellung, Chats, Anbieter, Nutzung). Unter
  **Darstellung**: Farbschema, Akzentfarbe und der **Chat-Hintergrund** (schlicht oder ein dezentes Muster in der
  Akzentfarbe: Blasen, Doodles mit Entwickler-Symbolen, Kosmos mit Planeten und Sternen oder Fische).

## Aktualisieren

Die App schaut kurz nach dem Start und danach alle paar Stunden auf GitHub nach neuen Versionen (`git fetch` im
Ordner der App). Angeboten wird nur, was die [Tests](#tests) bestanden hat; ob etwas Neueres noch darauf wartet,
steht unter Einstellungen → **Updates**. Gibt es eine neue Version, hat dein Profilbild unten links einen Punkt; im Profil-Menü steht dann
**Update verfügbar** mit der Liste der Änderungen, und **Aktualisieren und neu starten** holt sie (nur
vorwärts, ohne eigene Commits anzutasten) und startet die App neu, mit neuen Requirements, falls nötig. Unten im Profil-Menü stehen die
installierte Version und **Nach Updates suchen**.

Hat der Ordner eigene Änderungen oder Commits, aktualisiert die App nicht, sondern sagt, was im Weg ist; dann
selbst mit `git` zusammenführen. Für die Suche fragt die App nie nach einem Passwort oder einer Passphrase: Ist der
SSH-Schlüssel gerade nicht verfügbar, versucht sie es bei GitHub über HTTPS (das geht bei öffentlichen
Repositories).

## Anbieter

Unter **Einstellungen → Anbieter** kannst du weitere Dienste hinzufügen:

- **Open WebUI:** Basis-URL der Instanz. Mit Shibboleth davor meldest du dich im eigenen Formular der App an
  (auch bei Instanzen, die nur Browser-Sitzungen erlauben), sonst auf der Webseite im App-Fenster. Oder mit
  einem API-Schlüssel der Instanz; dann speichert die App die Chats lokal.
- **OpenAI-kompatibel:** Basis-URL inkl. `/v1` und API-Schlüssel, z. B. OpenAI, OpenRouter, Gemini
  (`https://generativelanguage.googleapis.com/v1beta/openai`) oder die DeepSeek-API (`https://api.deepseek.com/v1`).
  Für Ollama/LM Studio auf `127.0.0.1` ist kein Schlüssel nötig. Modelle kannst du optional als Komma-Liste
  eintragen; sonst werden sie über `GET /models` geladen. Ändert sich die Basis-URL, wird der gespeicherte
  Schlüssel verworfen. Ihre Chats speichert die App lokal; Open-WebUI-Chats bleiben in Open WebUI. Die
  Seitenleiste zeigt beide zusammen.

Den früheren Anbieter **DeepSeek (Web)** gibt es nicht mehr: Er sprach die internen Endpunkte von
`chat.deepseek.com` an, und DeepSeek sperrt Konten dafür. Beim ersten Start entfernt die App seinen Eintrag, sein
Browserprofil und das Proof-of-Work-Modul; lokal gespeicherte Chats bleiben. DeepSeek geht weiter über die
offizielle API (siehe oben).

Im Chat stehen nur Modelle angemeldeter Anbieter zur Auswahl. Modelle heißen intern `<anbieter-id>/<modell>`,
z. B. `eduki/kolibri-1`. Alte Modellnamen ohne Präfix gehen weiter an den
Standard-Anbieter.

**Tools über den Prompt:** Manche Server reichen die Tools nicht an das Modell weiter. Bei EDU-KI betrifft das
`claude-sonnet-5-rptu`: Claude antwortet dann mit Text wie „**Tool: execute_command**“, statt ein Tool
aufzurufen. Dieses Modell und `gpt-oss-120b` sind schon voreingestellt. Trag weitere solche Modell-IDs in der Anbieter-Karte unter **Tools über den Prompt** ein. Dann beschreibt
der Proxy die Tools im Systemprompt und wandelt die ```` ```tool ````-Blöcke der Antwort in normale Tool-Aufrufe
um (`backends/emulate.py`; schreibt ein DeepSeek-Modell stattdessen sein eigenes DSML-Format, wird das
ebenfalls erkannt). Ohne gewählten Ordner bekommen solche Modelle frühere Tool-Aufrufe im
Chat als Text.

Das erkennt der Proxy auch selbst: Schreibt ein Modell einen Tool-Aufruf als Text (eine Zeile `Tool: list_dir`
und danach JSON) oder lehnt der Anbieter Tool-Ergebnisse ab (z. B. Claude hinter LiteLLM:
`Unexpected role "tool"`), blendet er das aus, schickt die Anfrage noch einmal mit den Tools im Prompt und bleibt
für dieses Modell dabei, bis die App beendet wird. Dauerhaft geht das über den Eintrag oben.

### Aufbau

Jeder Anbieter-Typ ist eine Klasse in `edu_ki_proxy/backends/` (`openwebui.py`,
`openai_compat.py`) mit derselben Schnittstelle (`backends/base.py`): Login-Art, Sitzungsprüfung, Modelle,
Chat im OpenAI-Format und optional ein eigener Chatverlauf. Server, App und CLI kennen nur diese
Schnittstelle; ein neuer Anbieter ist eine neue Datei plus ein Eintrag in `backends/__init__.py`.
`backends/emulate.py` bildet Tool-Aufrufe für Modelle nach, die keine Tools bekommen.
`providers.py` speichert die eingerichteten Anbieter und Sitzungen, `usage.py` das Nutzungsprotokoll,
`trace.py` das Debug-Log.

## Auf einem anderen Rechner arbeiten (SSH)

Chip **Lokal** → **SSH** → **SSH-Verbindung hinzufügen…**: Name, Host (`user@host` oder ein Alias aus `~/.ssh/config`),
Port, Schlüssel und Startordner angeben und mit **Verbindung testen** prüfen. Danach den Ordner auf dem Server
wählen. Agent-Werkzeuge, Datei-Bereich, HTML-Vorschau und Terminal laufen dann auf dem Server, nicht auf deinem Rechner.

- **Anmeldung:** über dein `ssh` mit Schlüssel oder `ssh-agent`. Die Werkzeuge fragen nie nach einem Passwort;
  nur das Terminal kann eines abfragen.
- **Server:** Linux/Unix mit `sh`, `find`, `grep` und GNU-coreutils (`realpath -m`, `timeout`). Der Test meldet, was fehlt.
- **Hostschlüssel:** werden nie abgeschaltet. Für einen neuen Server gibt es die Option „beim ersten Verbinden
  akzeptieren“; ein später geänderter Schlüssel wird weiter abgelehnt.
- Neue Chats starten immer **lokal**. Die Verbindung gehört zum Chat und wird mit ihm gespeichert.
- Gespeichert werden nur Name, Host, Port und Schlüsselpfad (`~/.config/edu-ki-proxy/ssh.json`), keine Passwörter.
  Eine eigene ssh-Konfiguration statt `~/.ssh/config`: `EDU_KI_SSH_CONFIG=/pfad`.
- Dateiwerkzeuge bleiben im gewählten Ordner (auch über Symlinks, auf dem Server geprüft), `~/.ssh`, `~/.gnupg`
  und Dateien in `.git` schreibt das Modell nicht. Befehle sind auf dem Server **nicht** abgeschottet: Die App fragt
  vor jedem einzelnen, auch bei „Auto“.

## Mit opencode

Solange die App läuft, ist der Proxy unter `http://127.0.0.1:8787/v1` erreichbar. Ohne App:
`.venv/bin/python -m edu_ki_proxy serve` (Port mit `--port`, dann auch die `baseURL` unten anpassen).
In einer `opencode.json` im Projektordner den Proxy als Anbieter eintragen (Modelle mit `python -m edu_ki_proxy models` auflisten):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "proxy": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Lokaler Proxy",
      "options": { "baseURL": "http://127.0.0.1:8787/v1", "apiKey": "unused" },
      "models": {
        "eduki/kolibri-1": { "name": "Kolibri 1" }
      }
    }
  }
}
```

```bash
opencode -m proxy/eduki/kolibri-1
```

Die Modell-ID im Proxy ist `<anbieter-id>/<modell>`; im opencode-Config ist der Schlüssel unter `models`
genau diese ID, der Provider-Name davor (`proxy`) ist frei wählbar. `python -m edu_ki_proxy models` zeigt alle
IDs. Weitere Befehle:
`login [--provider ID]` (Hochschul-Anmeldung im Terminal; andere Anbieter oder mit `--browser` im
Chromium-Fenster), `providers` (konfigurierte Anbieter),
`tooltest <modell>` (prüft, ob ein Modell Werkzeugaufrufe kann).

## Wo liegen meine Daten?

`~/.config/edu-ki-proxy/` (anderer Ort: Umgebungsvariable `EDU_KI_HOME`). Dort liegen die Anbieter und
Sitzungen (`providers.json`, nur für dich lesbar; bei Hochschul-Anmeldung auch die Cookies der Hochschule für die
stille Neuanmeldung, nie das Passwort), lokale Chats (`chats/`), die Browserprofile für den
Chromium-Login (`browser-profile-<id>/`), die Fenster-Daten mit Einstellungen und das Nutzungsprotokoll.
`state.json` stammt von älteren Versionen und wird nur beim ersten Start übernommen. `sandbox-home/` enthält je
Arbeitsordner das Home-Verzeichnis, das Befehle des Modells in der Abschottung sehen (Caches von pip, npm usw.);
löschen ist harmlos. `mcp.json` (nur für dich lesbar) hält die MCP-Server mit ihren Schlüsseln, `mcp/<id>/` ist
der Ordner jedes Servers (Playwright legt dort Seiten-Snapshots und Screenshots ab). Der Menü-Eintrag von `install.sh` liegt in
`~/.local/share/applications/de.edu_ki_rlp.code.desktop`, sein Symbol unter `~/.local/share/icons/hicolor/`.
Anmeldedaten löschen: in der App abmelden (entfernt auch die Cookies und gespeicherten Sitzungen der Anbieter
im Fenster; nur Dateien zu löschen reicht nicht, die Hochschule könnte dich sonst ohne Passwort wieder anmelden).
Andere Instanz: `EDU_KI_BASE=https://…`. Anderer Browser für den Chromium-Login: `EDU_KI_BROWSER=/pfad`.

## Fehlersuche

- **Debug-Log**: `python3 -m edu_ki_proxy app --debug` (auch `serve --debug` oder `EDU_KI_DEBUG=1`) schreibt
  nach `~/.config/edu-ki-proxy/debug.log` (rotiert bei 10 MB). Pro Chat-Anfrage, unter einer gemeinsamen ID:
  was die App schickt, was an den Anbieter geht und von ihm kommt, der vollständige Modelltext, was bei der App
  ankommt, die ausgeführten Tools und die Fehler der App. Das Log enthält Prompts und Dateiinhalte, aber keine
  Sitzungsschlüssel, und ist darum nur auf Wunsch an.
- **Port 8787 belegt** (App startet nicht): `fuser -k 8787/tcp`, dann neu starten.
- **„GTK-Fenster nicht verfügbar“, Chromium-Fenster statt App-Fenster**: PyGObject, GTK 4, libadwaita oder
  WebKitGTK 6 fehlen, Pakete siehe [Voraussetzungen](#voraussetzungen). Steht dort
  `module 'gi' has no attribute 'require_version'`, gibt es zwar einen Ordner `gi` (in Klammern dahinter),
  aber kein PyGObject, meist weil ein anderes Paket nur `gi/overrides/` mitbringt. Dann PyGObject installieren.
  Prüfen: `.venv/bin/python -c "import gi; print(gi.__path__); gi.require_version('WebKit', '6.0')"`.
- **Fenster bleibt leer / 403**: Die App akzeptiert nur Anfragen von `127.0.0.1:<Port>`. Nicht über eine andere
  Adresse oder einen Proxy aufrufen.
- **Modell antwortet nicht mit Werkzeugen**: nicht alle Modelle können das. `qwen3.5-397b` und
  `deepseek-v4-flash` wurden getestet. Für Modelle, die keine Tools bekommen: **Tools über den Prompt** (oben).
- **Google-Anmeldung meldet „Browser nicht sicher“**: per E-Mail/Telefon anmelden, oder mit
  `EDU_KI_BROWSER=/usr/bin/google-chrome` ein installiertes Chrome statt Chromium versuchen.

## Sicherheit in Kürze

Der Server hört nur auf `127.0.0.1` und prüft Host und Origin, damit andere Webseiten ihn nicht nutzen können
(auch für das Terminal). Die Dateiwerkzeuge bleiben im gewählten Ordner, Befehle laufen abgeschottet (siehe unten).
Die HTML-Vorschau läuft in einer Sandbox ohne Zugriff auf die App.

### Abschottung

Ein Modell kann sich verleiten lassen, etwa von Anweisungen in einer README oder einem Suchergebnis. Darum
läuft jeder Befehl des Modells (`bash`) lokal in [bubblewrap](https://github.com/containers/bubblewrap):

- **Dateien:** Mit dir geteilt ist nur der Arbeitsordner; das System ist schreibgeschützt, `/tmp` für jeden Befehl neu.
  Statt deines Home-Verzeichnisses gibt es je Arbeitsordner ein eigenes (`sandbox-home/`, so erreicht nichts von einem
  Projekt ein anderes), darin schreibgeschützt Werkzeuge wie `~/.local/bin` oder `~/.cargo/bin`.
  Die Sitzungen der App, `~/.ssh` und `~/.gnupg` bleiben verborgen, auch wenn der Arbeitsordner sie enthält.
- **Git:** Das Modell darf committen, aber `.git/hooks` und `.git/config` nicht ändern: Die führt dein eigenes git
  später ohne Abschottung aus. Legt ein Befehl ein neues Repository an, entfernt die App danach Hooks und alle
  Einstellungen außer Name, E-Mail, Remotes und Branches.
- **Umgebung und Prozesse:** keine Umgebungsvariablen der App (kein ssh-agent, D-Bus, Schlüsselbund oder Bildschirm),
  nicht der Name und die Machine-ID deines Rechners; alles, was ein Befehl startet, endet mit ihm.
- **Nix:** Programme aus `/nix/store` (auch aus einer `nix develop`-Shell, in der die App gestartet wurde) laufen,
  der Nix-Daemon ist aber nicht erreichbar: Er baut außerhalb der Abschottung, auch mit Netz, und wer in
  `trusted-users` steht, hat über ihn praktisch root-Rechte. Also kein `nix-shell -p …` in abgeschotteten Befehlen.
- **Netz:** aus. Mit **Internet für Befehle** (pro Chat) geht es über `pasta` ins Internet, aber nicht zu deinem
  Rechner selbst, also auch nicht zu dieser App. Dein Heimnetz und VPNs (z. B. Tailscale) sind dann erreichbar.

Nicht abgeschottet sind Befehle auf SSH-Servern, auf Rechnern ohne bubblewrap oder wo es nicht startet, und in
Chats, in denen du die **Abschottung** ausschaltest (z. B. für `nix-shell -p …`): Dort fragt die App vor jedem
einzelnen, auch bei „Auto“ – nur **Full Auto** überspringt nach ausdrücklicher Bestätigung alle Rückfragen.
Bei **Auto mit Prüfung** beurteilt das Modell des Chats jeden dieser Befehle vorher. Es sieht dafür den Befehl, die
Skripte, die er aufruft, die in diesem Chat vom Modell geänderten Dateien und deine letzten Nachrichten, aber keine Webseiten oder Dateien aus dem Gespräch, die es
beeinflussen könnten. Befehle wie `sudo`, `rm -rf` oder `git push`, unklare Antworten und Zeitüberschreitungen landen
immer bei dir. Das ist ein Filter und kein Ersatz für die Abschottung: Das Modell kann sich irren.
Dasselbe gilt für MCP-Server: Ein Programm läuft abgeschottet wie ein Befehl, mit
Internet über `pasta` und einem eigenen Ordner statt des Arbeitsordners; so erreicht auch der eingebaute Browser
weder deine Dateien noch diese App. Geht das nicht (kein bubblewrap oder kein `passt`) oder ist die Abschottung
beim Server aus, fragt die App vor jedem seiner Aufrufe (außer bei Full Auto). Was die Abschottung nicht abdeckt: Dateien im Ordner sieht der Anbieter des
Modells; Code, den das Modell schreibt und den du später selbst startest (`npm run …`, ein Makefile), läuft mit
deinen Rechten. Wählst du dein ganzes Home-Verzeichnis als Arbeitsordner, ist auch alles darin freigegeben.

Gebündelte Bibliotheken (`edu_ki_proxy/static/vendor/`): highlight.js (BSD-3-Clause), xterm.js (MIT), marked (MIT),
DOMPurify (Apache-2.0 oder MPL-2.0).

## Tests

```bash
pip install -r requirements-dev.txt
playwright install chromium      # nur, wenn kein Chromium installiert ist
python -m pytest                 # knapp zwei Minuten; einzelne: python -m pytest -k undo
```

Die Tests starten die App mit eigenem, leerem Home-Verzeichnis, bedienen ihr Fenster in Chromium ohne Oberfläche und
stellen Modell und Open WebUI selbst nach (`tests/fakes.py`); sie brauchen keine Anmeldung und kosten kein Budget.
Ob EDU-KI selbst sich geändert hat, merken sie nicht. Auf GitHub laufen sie bei jedem Push
(`.github/workflows/tests.yml`).

Sind sie auf `main` durch, rückt GitHub den Zweig `tested` auf diesen Commit nach; nur bis dahin aktualisiert sich die
App bei den Nutzern. Schlagen sie fehl, bleibt es bei der letzten guten Version, bis ein späterer Commit besteht oder der
Lauf auf GitHub erfolgreich wiederholt wird. `tested` bitte nicht von Hand ändern.
