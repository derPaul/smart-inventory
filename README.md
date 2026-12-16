# Smart Inventory für Home Assistant

Inventarverwaltung für Haus & Wohnung als Home-Assistant-Integration – mit eigenem
Seitenleisten-Panel, Anleitungen/Dokumenten pro Artikel, automatischer Zeitwert-Berechnung
und Sensoren für den Gesamtwert (z. B. für die Hausratversicherung).

![Panel](docs/panel.png)

## Funktionen

| Feld | Beschreibung |
|------|--------------|
| **Artikel** | Bezeichnung, Hersteller, Modell, Seriennummer |
| **Herstellerlink** | Produktseite beim Hersteller |
| **Kategorie** | frei wählbar, mit Vorschlägen aus bestehenden Kategorien |
| **Anleitungen** | beliebig viele Links *oder* hochgeladene Dateien (PDF, Bilder …) |
| **Ort im Haus** | Raum = Home-Assistant-Bereich (Area) + genauer Ort („Regal links, 2. Fach“) |
| **Kaufwert** | Kaufpreis, Kaufdatum, Händler, Garantie bis |
| **Zeitwert** | wird linear abgeschrieben (Nutzungsdauer pro Artikel oder global) oder manuell überschrieben |
| **Menge** | Anzahl gleicher Stücke; Kaufwert gilt pro Stück |
| **Status** | `active`, `pending` (automatisch erkannt, noch zu prüfen), `disposed` (ausgemustert) |

* **Panel „Inventar“** in der Seitenleiste: Suche, Filter nach Kategorie/Raum/Status,
  Anlegen/Bearbeiten/Löschen, Anleitungen hochladen und öffnen.
* **Sensoren**: Anzahl Artikel, Kaufwert gesamt, Zeitwert gesamt, zu prüfende Artikel.
* **E-Mail-Import** aus Gmail, WEB.DE, GMX oder jedem IMAP-Postfach, lokal ausgewertet (siehe unten).
* **Services** (für Automationen/Skripte): `smart_inventory.add_item`, `update_item`,
  `remove_item`, `add_manual`, `scan_email`. `add_item` liefert die neue `item_id` als Response zurück.
* **Event** `smart_inventory_changed` bei jeder Änderung.

## Datenhaltung

* SQLite-Datenbank: `/config/smart_inventory.db`
* Hochgeladene Dateien: `/config/smart_inventory/manuals/`

Beides liegt im Config-Verzeichnis und ist damit automatisch in Home-Assistant-Backups enthalten.

## Installation

### Über HACS (empfohlen)
1. HACS → ⋮ → *Benutzerdefinierte Repositories* → URL dieses Repos, Typ **Integration**.
2. „Smart Inventory“ installieren und Home Assistant neu starten.
3. *Einstellungen → Geräte & Dienste → Integration hinzufügen → Smart Inventory*.

### Manuell
Ordner `custom_components/smart_inventory` nach `/config/custom_components/` kopieren,
Home Assistant neu starten, Integration hinzufügen.

### Einstellungen
* **Standard-Nutzungsdauer** (Jahre) – Basis für den Zeitwert, wenn beim Artikel keine eigene angegeben ist.
* **Mindest-Restwert** (%) – der Zeitwert fällt nie unter diesen Anteil des Kaufpreises.

## Beispiel: Artikel per Automation/Skript anlegen

```yaml
action: smart_inventory.add_item
data:
  name: Akkuschrauber
  manufacturer: Bosch
  manufacturer_url: https://www.bosch-diy.com/
  category: Werkzeug
  area_id: keller
  location: Werkbank, Schublade 1
  purchase_date: "2026-11-28"
  purchase_price: 129.99
response_variable: result   # result.item_id
```

## Automatischer Import aus E-Mails

Smart Inventory durchsucht deine Postfächer per IMAP nach Bestellbestätigungen und
Rechnungen und legt erkannte Artikel mit Status **„Zu prüfen“** an. Im Panel bestätigst du
sie mit einem Klick, bearbeitest sie oder verwirfst sie.

**Datenschutz:** Die Auswertung läuft **vollständig lokal** auf dem Home-Assistant-Gerät.
Postfächer werden nur lesend geöffnet: Mails werden weder als gelesen markiert noch
verschoben oder gelöscht. Heruntergeladen werden nur Mails, deren Betreff zu den
Stichwörtern passt.

### Konto einrichten
*Einstellungen → Geräte & Dienste → Smart Inventory → „E-Mail-Konto hinzufügen“*

| Anbieter | Vorbereitung |
|----------|--------------|
| **Gmail** | 2-Schritt-Bestätigung aktivieren, unter <https://myaccount.google.com/apppasswords> ein App-Passwort erzeugen und dieses statt des normalen Passworts eintragen. Für archivierte Mails als Ordner `INBOX, [Gmail]/Alle Nachrichten` eintragen. |
| **WEB.DE / GMX** | Im Webmail unter *Einstellungen → POP3/IMAP Abruf* den Zugriff per IMAP erlauben. Dann E-Mail-Adresse + normales Passwort. |
| Andere | Beliebiger IMAP-Server (SSL, Port 993). |

### So wird ausgewertet
1. **Vorfilter** auf den Betreff (Stichwörter wie „Bestellung“, „Rechnung“ …; Ausschlüsse
   wie „Storno“, „Rücksendung“), beides in den Optionen anpassbar.
2. **Strukturierte Shop-Daten** (schema.org/JSON-LD), wenn der Shop sie mitschickt: exakte
   Artikel, Preise, Marken.
3. **Regeln/Heuristik** für HTML-Tabellen und Text-Mails: Zeilen mit Artikelname, Menge und
   Preis; Summen-, Versand- und Steuerzeilen werden ignoriert.
4. Wird nichts erkannt, aber es ist eine Bestellung, wird optional ein Platzhalter
   „Einkauf bei …“ mit dem Gesamtbetrag angelegt.

Zusätzlich übernommen: Händler, Kaufdatum, Bestellnummer, Menge und **PDF-Rechnungen**
(werden als Dokument am Artikel gespeichert).

**Keine Duplikate:** Jede Mail wird nur einmal ausgewertet (auch wenn sie in zwei Konten
liegt), und dieselbe Bestellung erzeugt keine doppelten Artikel, z. B. aus Bestell- und
Versandbestätigung. Verworfene Artikel kommen nicht wieder.

**Doubletten-Kontrolle:** Haben zwei Einträge dieselbe Bestellnummer und denselben Preis,
ist es in der Regel derselbe Artikel unter leicht anderem Namen. Solche Einträge werden in
der Liste gruppiert und als „Doublette ×N“ markiert. Mit „Nur Doubletten“ siehst du nur
diese; „Doubletten bereinigen“ behält pro Gruppe einen Eintrag (bestätigte zuerst, sonst den
vollständigsten Namen), in der Detailansicht wählst du mit „Diesen behalten“ selbst.
Bestätigte Artikel werden dabei nie gelöscht.

**Saubere Bezeichnungen:** HTML-Reste, Entities, Klammern und abgeschnittene Endungen
(„|...“) werden entfernt; Feldzeilen wie „Größe: S/M“ oder „Lieferart: …“ gelten nicht als
Artikel.

**Abruf:** standardmäßig stündlich (einstellbar, 0 = nur manuell), über den Button
„✉ E-Mails prüfen“ im Panel oder die Aktion `smart_inventory.scan_email`. Beim ersten
Abruf wird 90 Tage zurückgesucht (einstellbar). „Protokoll“ im Panel zeigt, welche Mails
wie ausgewertet wurden.

### Optional: KI-Auswertung im Heimnetz (Ollama)
Die Regeln funktionieren ohne KI. Wer einen Rechner mit [Ollama](https://ollama.com) im
Heimnetz hat (ein Raspberry Pi ist dafür zu schwach), kann in den Optionen dessen Adresse
eintragen, z. B. `http://192.168.1.50:11434`, Modell z. B. `qwen2.5:7b`. Dann werden Mails
ohne strukturierte Shop-Daten zusätzlich vom Modell ausgewertet. Die Daten bleiben im
eigenen Netz. Ist der Server nicht erreichbar, greifen automatisch wieder die Regeln.

## Entwicklung

```bash
pip install -r requirements_test.txt
pytest
```
