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
| **Status** | `active`, `pending` (automatisch erkannt, noch zu prüfen), `disposed` (ausgemustert) |

* **Panel „Inventar“** in der Seitenleiste: Suche, Filter nach Kategorie/Raum/Status,
  Anlegen/Bearbeiten/Löschen, Anleitungen hochladen und öffnen.
* **Sensoren**: Anzahl Artikel, Kaufwert gesamt, Zeitwert gesamt, zu prüfende Artikel.
* **Services** (für Automationen/Skripte): `smart_inventory.add_item`, `update_item`,
  `remove_item`, `add_manual` – `add_item` liefert die neue `item_id` als Response zurück.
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

## Roadmap: Automatischer Import aus E-Mails

Die Datenstruktur ist dafür bereits vorbereitet:

* `source` / `source_ref` – Herkunft eines Artikels (z. B. `email` + Message-ID). Die Kombination
  ist eindeutig, dieselbe Bestellmail erzeugt also nie doppelte Einträge.
* Status `pending` – automatisch erkannte Artikel landen in „Zu prüfen“ und werden im Panel
  mit einem Klick bestätigt.

Geplanter Ablauf für den nächsten Schritt:
1. IMAP-Postfach (oder die HA-IMAP-Integration) periodisch nach Bestellbestätigungen /
   Rechnungen durchsuchen (Absender-/Betreff-Filter, z. B. Amazon, MediaMarkt, Otto …).
2. Artikel, Preis, Datum, Händler per Parser bzw. LLM (z. B. HA `ai_task`) extrahieren.
3. Über `smart_inventory.add_item` mit `status: pending`, `source: email`,
   `source_ref: <Message-ID>` eintragen; Rechnungs-PDF als Dokument anhängen.

## Entwicklung

```bash
pip install -r requirements_test.txt
pytest
```
