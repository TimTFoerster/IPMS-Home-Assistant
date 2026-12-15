# ISYGLT IPMS Home Assistant Integration

Diese Home-Assistant-Integration bindet ISYGLT-Gebäudeautomationsanlagen direkt über die lokale HTTP-API des ISYGLT IPMS-Servers (Jetty, Standard-Port `8080`) an. Sie wird über ein YAML/JSON-Anlagenmanifest konfiguriert.

## Aktuelle Hinweise
Alpha-Version! Es können noch Fehler auftreten und es wurden noch nicht alle Funktionen getestet. Die überarbeitete `climate`-Entity (inkl. negativer Sollwerte) ist bisher nur automatisiert getestet, noch nicht auf einer echten Anlage.

## Installation & Einrichtung

### 1. Integration installieren
  1. Öffne in Home Assistant **Einstellungen → Marketplace**.
  2. Klicke oben rechts auf "Über Link hinzufügen"
  2. Füge die URL dieses GitHub-Repositories mit der Kategorie **Integration** ein und installiere **ISYGLT IPMS**.
  3. Starte Home Assistant neu.

### 2. Anlagen-Manifest ablegen
1. Erstelle die Manifest-Datei (z. B. `anlage.yaml` oder `anlage.json`) mit allen Räumen (`locations`) und Entitäten (`entities`). Alternativ kannst du die bestehende `anlage.example.yaml` Beispiel-Datei bearbeiten.
2. Lege die Datei im Home-Assistant-Konfigurationsverzeichnis ab, z. B. unter `/config/isyglt/anlage.yaml`. (Installiere File Editor oder Studio Code Server App, um auf Dateien zuzugreifen.)

### 3. Integration in Home Assistant hinzufügen
1. Gehe zu **Einstellungen → Geräte & Dienste → Integration hinzufügen** und suche nach **ISYGLT IPMS**.
2. Gib folgende Daten ein:
   * **Protokoll:** `http://` (voreingestellt, editierbar)
   * **IP-Adresse/Hostname:** z. B. `192.168.178.71`
   * **Port:** z. B. `8080`
   * **IPMS-API-Pfad:** `/ipms` (voreingestellt, editierbar)
   * **Master-Alias:** z. B. `IPM1`
   * **Manifest-Pfad:** z. B. `isyglt/ipm1_eg.yaml` (das Verzeichnis `isyglt/` ist vorausgefüllt)
3. Nach dem Speichern werden alle Bereiche (**Areas**) aus `locations` sowie sämtliche Entitäten automatisch angelegt.

*(Hinweis: Bei mehreren IP-Mastern auf einem oder mehreren IPMS-Servern kannst du die Integration einfach mehrfach über **Integration hinzufügen** anlegen.)*

Die Verbindungsfelder und der Manifest-Pfad lassen sich später über **Einstellungen → Geräte & Dienste → ISYGLT IPMS → Konfigurieren** ändern. Home Assistant prüft dabei Verbindung und Manifest und lädt die Integration nach dem Speichern neu.

Entitäten und Geräte behalten dabei ihre IDs, Namen, Bereiche und Verläufe: Ihre internen IDs hängen nur am Integrations-Eintrag, nicht an IP-Adresse, Hostname oder Port des IPMS-Servers. Installationen aus älteren Versionen (deren IDs noch die Server-Adresse enthielten) werden beim ersten Start automatisch umgestellt.

Jeder Config Entry verwaltet genau einen IP-Master. Die IP-Adresse gehört zum IPMS-Server (dem PC mit IPMS), nicht zum IP-Master. Mehrere Master auf demselben IPMS-Server verwenden daher dieselben Verbindungsdaten; allein der Alias und das dazu passende Manifest unterscheiden sie. Lege beispielsweise zwei Manifeste mit den passenden `master.alias`-Werten und Markern an (`IPM1:...` bzw. `IPM2:...`) und füge sie als getrennte Integrations-Einträge hinzu:

* Protokoll `http://`, Host `192.168.178.71`, Port `8080`, Alias `IPM1`, Manifest `isyglt/ipm1_eg.yaml`
* Protokoll `http://`, Host `192.168.178.71`, Port `8080`, Alias `IPM2`, Manifest `isyglt/ipm2_og.yaml`

Jeder Eintrag unter `locations` benötigt `id` und `room`; `room` ist direkt der Home-Assistant-Bereichsname. `floor` wird als Home-Assistant-Etage angelegt und dem Bereich zugewiesen. Raum-Icons werden anhand gängiger deutscher und englischer Raumnamen automatisch als Material Design Icons ausgewählt (z. B. Wohnzimmer → Sofa, Bad → Dusche, Küche → Kochmütze); unbekannte Räume erhalten ein allgemeines Haus-Icon. Etagen wie EG/OG erhalten automatisch passende Level und Icons. `floor_level`, `icon` und `floor_icon` können diese Automatik im Manifest überschreiben. Bestehende Bereiche werden wiederverwendet und der Etage zugeordnet; vorhandene, manuell gesetzte Icons bleiben erhalten.

## Nutzung & Bedienung

* **Änderungen am Manifest übernehmen:** Wenn du `anlage.yaml` angepasst oder neu generiert hast, klicke unter **Einstellungen → Geräte & Dienste → ISYGLT IPMS** auf das **Drei-Punkte-Menü → Neu laden**. Ein Neustart von Home Assistant ist nicht erforderlich.
* **Lichter & Dimmer (`light`):**
  * **Schaltlichter (`bit`):** Ein- und Ausschalten über Bit-Merker.
  * **Dimmer (`dimmer`, `dimmer_tw`, `rgb`, `rgbw`):** Helligkeit (`0–255`) und Farben werden direkt als Byte-Wert geschrieben; beim Ausschalten (`0`) merkt sich Home Assistant die vorherige Helligkeit für das nächste Einschalten.
  * **Gemeinsames Dimmen („Gesamt Heller/Dunkler“):** Fasse mehrere Dimmer über **Einstellungen → Geräte & Dienste → Helfer → Gruppe → Lichtgruppe** zusammen, um sie gemeinsam über einen Slider zu regeln.
* **Rollladen, Markisen & Leinwände (`cover`):**
  * **Auf / Ab / Stopp:** Sendet einen Tastimpuls, die Selbsthaltung übernimmt das ISYGLT-Programm (`ROLLO`). Stopp sendet einen kurzen Impuls (`pulse_ms`) auf die Taste der laufenden Richtung.
  * **Impulszeit (`impulse_time_ms`, optional):** Entspricht dem `ROLLO`-Parameter „Zeit der Impulsfunktion“. Laut PD-Hilfe läuft der Motor nur, solange die Taste gedrückt ist, bis diese Zeit abgelaufen ist; erst danach geht er in Selbsthaltung. Bei Jalousien wird so mit kurzem Druck die Lamelle verstellt. Ist `impulse_time_ms` gesetzt (z. B. `700` für `7z`), hält Home Assistant die Taste zum Fahren `impulse_time_ms + pulse_ms` lang gedrückt. Stopp drückt dann kurz die Gegenrichtung (laut Hilfe schaltet das die Selbsthaltung ab und tippt nur kurz), und ein Lamellenschritt ist ein einzelner Tastendruck von `tilt_step_ms` (muss kürzer als `impulse_time_ms` sein). Ohne `impulse_time_ms` wird eine Impulszeit von `0s` angenommen: Jeder Impuls fährt in Selbsthaltung, und ein Lamellenschritt besteht aus Start-Impuls, Wartezeit `tilt_step_ms` und Stopp-Impuls.
  * **STOP-Taste (`stop_marker`, optional):** Für `ROLLO_AZS` (Tasten AUF, ZU, STOP) den STOP-Tastmerker als `stop_marker` angeben. Stopp und das Ende eines Lamellenschritts senden dann einen Impuls auf diese Taste, unabhängig von der Fahrtrichtung.
  * **Lamellenverstellung (Jalousien):** Ist `tilt_step_ms` konfiguriert, stehen in Home Assistant zusätzliche Tilt-Buttons bereit, die einen Start- und nach `tilt_step_ms` einen Stopp-Impuls senden.
* **Zentral-Aus & Taster-Impulse (`button`):** Löst beim Klick einen kurzen Tastimpuls (`pulse_ms`) auf den konfigurierten Merker aus.
* **Szenen:** Verwende die nativen **Home Assistant Szenen** (*Einstellungen → Automationen & Szenen → Szenen*). Um Szenen über physische ISYGLT-Wandtaster auszulösen, binde den Taster-Merker als `binary_sensor` ein und starte die Szene per Automation.
* **Einstellungsmerker (`number`) & Heizung (`climate`):** Nachlaufzeiten, Schwellwerte oder Raumregler-Sollwerte lassen sich direkt über Slider bzw. das Thermostat-Widget anpassen.
* **Raumregler (`climate`):**
  * Ist- und Solltemperatur sind Byte-Merker (z. B. aus dem PD-Baustein `RAUMREG`). `mode: signed_byte` (Standard) liest und schreibt Zweierkomplement, damit sind Temperaturen und Sollwerte von `-128` bis `127` Schritten möglich (z. B. Kühlräume oder Frostschutz). `mode: byte` liest `0..255`.
  * Umrechnung: `°C = Rohwert * temperature_scale + temperature_offset` (Standard `1.0` und `0`). `min_temp`/`max_temp` (Standard `5`/`35`) müssen in den Bytebereich passen, sonst meldet das Manifest einen Fehler. Für negative Sollwerte `min_temp` entsprechend setzen, z. B. `-30`.
  * `hvac_mode: heat` (Standard) oder `cool`. Der `valve_marker` wird dann als „Heizt“ bzw. „Kühlt“ angezeigt.
  * **Sollwert per TRFB:** Kopiert das PD-Programm die Sollwerte zyklisch aus Einstellungsmerkern in den Regler-Sollwert (z. B. `TRFB M92 SM101 = SZ_KEW_TAG`), würde ein direkt geschriebener `target_temp_marker` sofort überschrieben. Dann `target_temp_marker` auf den wirksamen Sollwert (`M92`) lassen und mit `target_temp_write_marker` (z. B. `SM101`) sowie optional `comfort_target_temp_write_marker` (z. B. `SM103`, gilt bei aktivem Komfort-Preset) die Quellmerker beschreiben. Weitere Sollwerte (Nacht, Urlaub) lassen sich als `number`-Entitäten einbinden.
  * **Tag/Nacht über Home Assistant (optional):** Mit `day_marker` (Bit, `1` = Tag) bietet das Thermostat die Presets „Zuhause“ (Tag), „Schlafen“ (Nacht) und, mit `comfort_marker`, „Komfort“. Komfort hat Vorrang; die Wahl von Tag oder Nacht setzt Komfort zurück. Voraussetzung: Das PD-Programm überschreibt `day_marker` nicht selbst (z. B. keine Schaltuhr per `OR` auf diesen Merker), und der Sollwert wird direkt auf `target_temp_marker` geschrieben, also ohne `target_temp_write_marker`. Ohne `day_marker` bleibt es bei „Eco“ (Normal) und „Komfort“.
* **Sperre, Störung & Verbindung (`enable_marker`, `fault_marker`, `NetworkError`):**
  * Ist ein `enable_marker` auf `0` (gesperrt) oder ein `fault_marker` auf `1` (Störung), wird die betroffene Entität in Home Assistant automatisch als `nicht verfügbar` markiert und der Grund in den Entitäts-Attributen angezeigt.
  * Der globale Diagnose-Sensor `binary_sensor.<master>_verbindung` meldet Verbindungs- oder Zyklusprobleme des IP-Masters.

## Merker und PD-Programm (laut ProgrammDesigner-Hilfe)

* **Nur Merker sind erreichbar:** Der IPMS-Server liest und schreibt ausschließlich Merker `M`, `SM`, `NE` und `NA` (jeweils `0..255`, Bits `.1` bis `.8`; virtuelle Master zusätzlich `V0..V999`). Ein- und Ausgänge (`E`, `A`, `AE`, `AA`), Fernbedienungskanäle (`F`, `FA`) und Modul-Errorbits (`ER`) sind über HTTP nicht erreichbar. Das PD-Programm muss sie auf Merker spiegeln, z. B. `KOPIE M218.3 = A23.4` für eine Rückmeldung oder `OR A23.4 = M217.3` als Schaltmerker. Das Manifest lehnt solche Marker beim Laden ab.
* **Words:** Angegeben wird der High-Byte-Merker, das Low-Byte ist der folgende Merker (wie bei `KOPIEW M4 = M1`). `M255`/`NE255` usw. können daher kein Word sein.
* **`M0` ist der Systemmerker:** Er wird vom Betriebssystem des Masters jeden Zyklus beschrieben (Reset-Bits, Blinktakte `M0.3`–`M0.7`) und darf nur gelesen werden.
* **Sondermerker `SM`:** Bleiben bei Spannungsausfall erhalten, werden aber nur ca. alle 2 Stunden ins EEPROM gesichert. Ein aus Home Assistant geänderter Sollwert kann nach einem Stromausfall also auf einen bis zu 2 Stunden alten Stand zurückfallen. Normale Merker `M` stehen nach einer Neuinitialisierung auf `0`.
* **Netzmerker bei GLT-Vernetzung:** Ist der Master per `MASTER`/`SERVER` vernetzt, werden `NE`-Blöcke (`NE0..NE63`, Alarm `NE64..NE79`, DCF77 `NE80..NE95`) vom Netz überschrieben. Dann für Befehle aus Home Assistant Merker außerhalb der übertragenen Blöcke verwenden.
* **Eintastendimmer `DIMMER_1T`:** Der Befehl hat ein eigenes Schaltbit; laut Hilfe setzt er den Dimmwert auf `0`, solange das Schaltbit aus ist (`DIMMER_1TA` behält den Wert). Ein `dimmer`, der nur den Dimmwert-Merker schreibt, schaltet einen solchen Kreis deshalb nicht zuverlässig ein. Vor dem Einsatz auf der Anlage testen; sonst den Kreis im PD über einen eigenen Merker ansteuern.
* **Raumregler (`RAUMREG`):** Für den Sollwert-Merker zum Regler gilt laut Hilfe `0` = „Wert wird ignoriert“ und `255` = Zwangsspülung (Ventil 100 %). `min_temp` deshalb nicht auf `0` setzen.

## Vollständiges Manifest-Beispiel (`anlage.yaml`)

```yaml
schema_version: 1
master:
  alias: "IPM1"
  scan_interval: 1.0
  pulse_ms: 150

locations:
  - id: "wohnhaus_og_bad"
    building: "Wohnhaus"
    floor: "OG"
    room: "Bad"
  - id: "wohnhaus_eg_wz"
    building: "Wohnhaus"
    floor: "EG"
    room: "Wohnzimmer"

entities:
  # 1. Schaltlicht (Bit)
  - id: "og_bad_sk4"
    name: "Bad Schaltkreis 4"
    platform: "light"
    mode: "bit"
    location_id: "wohnhaus_og_bad"
    state_marker: "IPM1:NA64.1"
    command_marker: "IPM1:NA64.1"

  # 2. Byte-Dimmer (reines Byte 0..255, kein Schaltbit nötig)
  - id: "og_bad_spiegel"
    name: "Bad Spiegel"
    platform: "light"
    mode: "dimmer"
    location_id: "wohnhaus_og_bad"
    brightness_marker: "IPM1:M56"
    default_brightness: 255
    enable_marker: "IPM1:NE64.1"       # optional: 0 = unavailable (gesperrt)
    fault_marker: "IPM1:NE64.2"        # optional: 1 = unavailable (Störung)

  # 3. Tunable White (Helligkeit + Farbtemperatur als Byte)
  - id: "eg_wz_tw"
    name: "Wohnzimmer Decke TW"
    platform: "light"
    mode: "dimmer_tw"
    location_id: "wohnhaus_eg_wz"
    brightness_marker: "IPM1:M32"
    color_temp_marker: "IPM1:M33"
    min_kelvin: 2700
    max_kelvin: 6500

  # 4. RGB / RGBW Licht
  - id: "eg_wz_rgbw"
    name: "Wohnzimmer Voute RGBW"
    platform: "light"
    mode: "rgbw"
    location_id: "wohnhaus_eg_wz"
    red_marker: "IPM1:M34"
    green_marker: "IPM1:M35"
    blue_marker: "IPM1:M36"
    white_marker: "IPM1:M37"

  # 5. Steckdose / Sonstiger Aktor (Bit, kein mode nötig)
  - id: "og_bad_whirlpool"
    name: "Steckdose Whirlpool"
    platform: "switch"
    device_class: "outlet"
    location_id: "wohnhaus_og_bad"
    state_marker: "IPM1:M49.2"
    command_marker: "IPM1:M49.2"

  # 6. Cover (Rollladen, Markise, Leinwand, Jalousie mit Lamellen-Tippbetrieb)
  - id: "eg_wz_leinwand"
    name: "Leinwand"
    platform: "cover"
    device_class: "shade"
    location_id: "wohnhaus_eg_wz"
    up_marker: "IPM1:NE73.2"
    down_marker: "IPM1:NE73.1"
    moving_up_marker: "IPM1:NA73.2"    # optional
    moving_down_marker: "IPM1:NA73.1"  # optional

  - id: "eg_wz_jalousie"
    name: "Jalousie Süd"
    platform: "cover"
    device_class: "blind"
    location_id: "wohnhaus_eg_wz"
    up_marker: "IPM1:NE74.1"
    down_marker: "IPM1:NE74.2"
    impulse_time_ms: 700               # optional: ROLLO "Zeit der Impulsfunktion" (hier 7z)
    tilt_step_ms: 300                  # optional: Lamellenschritt; mit impulse_time_ms ein Tastendruck von 300 ms
    # stop_marker: "IPM1:NE74.3"       # optional: STOP-Taste eines ROLLO_AZS

  # 7. Impuls-Button (Zentral-Aus, Tor-Taster)
  - id: "eg_zentral_aus"
    name: "Zentral Aus Wohn/Ess"
    platform: "button"
    location_id: "wohnhaus_eg_wz"
    command_marker: "IPM1:NE95.1"

  # 8. Einstellungsmerker / Parameter (Number: z. B. Nachlaufzeit BWM, Dämmerungsschwelle)
  - id: "og_bad_bwm_nachlauf"
    name: "Nachlaufzeit BWM Bad"
    platform: "number"
    mode: "byte"                       # optional: byte (Default) | word | signed_byte | signed_word
                                       # word: marker = High-Byte (z. B. M120), Low-Byte ist der Folgemerker (M121)
    entity_category: "config"
    location_id: "wohnhaus_og_bad"
    marker: "IPM1:M101"
    min_value: 1
    max_value: 120
    step: 1
    unit_of_measurement: "min"

  # 9. Raumregler (Climate)
  - id: "eg_wz_heizung"
    name: "Heizung Wohnzimmer"
    platform: "climate"
    location_id: "wohnhaus_eg_wz"
    # Optional direct assignment overrides device_groups rules.
    # device_group: "Heizkreis Wohnzimmer"
    current_temp_marker: "IPM1:M96"
    target_temp_marker: "IPM1:M92"
    comfort_marker: "IPM1:NE1.1"
    valve_marker: "IPM1:NA1.5"
    temperature_scale: 1.0
    # mode: "signed_byte"                     # signed_byte (Default) | byte
    # temperature_offset: 0
    # min_temp: 5
    # max_temp: 35
    # hvac_mode: "heat"                       # heat (Default) | cool
    # Sollwert wird im PD per TRFB aus Einstellungsmerkern kopiert:
    # target_temp_write_marker: "IPM1:SM101"
    # comfort_target_temp_write_marker: "IPM1:SM103"
    # Tag/Nacht-Umschaltung durch Home Assistant (Presets Zuhause/Schlafen):
    # day_marker: "IPM1:NE7.1"

  # 9b. Kühlraum mit negativem Sollwert
  - id: "kuehlraum"
    name: "Kühlraum"
    platform: "climate"
    location_id: "wohnhaus_eg_wz"
    current_temp_marker: "IPM1:M110"
    target_temp_marker: "IPM1:M111"
    valve_marker: "IPM1:NA2.1"
    hvac_mode: "cool"
    min_temp: -30
    max_temp: 10

  # 10. Sensor & Binärsensor
  - id: "aussen_temp"
    name: "Außentemperatur"
    platform: "sensor"
    mode: "signed_byte"                # byte (Default) | signed_byte | word | signed_word
    device_class: "temperature"
    unit_of_measurement: "°C"
    location_id: "wohnhaus_eg_wz"
    state_marker: "IPM1:NE31"

  - id: "aussen_lux"
    name: "Helligkeit Nord"
    platform: "sensor"
    mode: "word"
    device_class: "illuminance"
    unit_of_measurement: "lx"
    location_id: "wohnhaus_eg_wz"
    state_marker: "IPM1:NE50"                  # High-Byte, Low-Byte = NE51

  - id: "eg_wz_bwm"
    name: "Bewegungsmelder Wohnzimmer"
    platform: "binary_sensor"
    device_class: "motion"
    location_id: "wohnhaus_eg_wz"
    state_marker: "IPM1:M198.7"

# Optional: device_groups: Damit können Regeln festegelegt werden, nach denen in HA Geräte-Gruppen erstellt werden. Das führt dazu, dass die Entities im Dashboard automatisch in Kategorien wie Steckdosen, Sensoren, Taster usw eingeteilt werden. Die Regel, die zuerst zutrifft, hat Priorität. Geräte-Gruppen werden als Child-Gerät vom IP-Master dargestellt.
device_groups:
  - name: "Heizkreis Wohnzimmer"
    platform: ["climate", "number"] # climate ODER number
    id_prefix: "eg_wz_heizung"
    # Bedingungen werden mit UND verknüpft
    # Regeln unterstützen außerdem device_class, mode und id_contains.
    # platform, device_class und mode akzeptieren jeweils einen String oder eine Liste.
```

<!-- ha-marketplace:exclude-start -->
## Weitere Infos

1. **Kein langer Tastendruck:** Szenen werden über native Home-Assistant-Szenen gelöst, gemeinsames Heller/Dunkler über native HA-Lichtgruppen (`light` Group).
2. **Reine Byte-Dimmer:** Dimmer benötigen im PD-Programm kein zusätzliches Rückmelde- oder Schaltbit. Ausschalten schreibt `0` (`WRITE_BYTE`), Einschalten ohne Helligkeitsangabe stellt den letzten gemerkten Wert > 0 (oder `default_brightness`) wieder her.
3. **Cover-Logik & Lamellen-Tippbetrieb:** `up_marker` und `down_marker` senden nur kurze Impulse (`pulse_ms`), weil das PD-Programm die Selbsthaltung übernimmt. Ein erneuter Impuls auf die aktive Richtung stoppt den Motor. Ist `tilt_step_ms` gesetzt, unterstützen die Tilt-Buttons (`open_cover_tilt` / `close_cover_tilt`) das schrittweise Verstellen der Lamellen über einen Start-Impuls gefolgt von einem Stopp-Impuls nach `tilt_step_ms`.
4. **Einstellungsmerker (`number`):** Werte wie Nachlaufzeiten (`M101`, `SM...`) oder Schwellwerte werden über `number`-Entitäten lesbar und schreibbar (`WRITE_BYTE` / `WRITE_WORD`), unabhängig davon, ob die Logik auf dem IP-Master oder in Home Assistant läuft.
5. **Enable- & Fault-Marker:** Werden intern ausgewertet (`enable_marker == 0` oder `fault_marker == 1` → Entität wird `unavailable` mit Diagnose-Attribut).
6. **NetworkError:** Wird als globaler Diagnose-`binary_sensor` pro IP-Master abgebildet. Antwortet der IPMS-Server, hat aber keine Daten für den Master (`poolStatus: NO_LABELSET_DATA`, z. B. Master nicht verbunden), bleibt die Integration geladen, der Sensor ist `aus` und alle Entitäten des Masters sind `unavailable`, bis wieder Daten kommen.
7. **Bit-Merker brauchen die Bitnummer:** Felder, die ein einzelnes Bit lesen oder schalten (`state_marker` von Schaltern, `command_marker`, `up_marker`, `enable_marker` …), müssen die Form `IPM1:NE16.3` haben. Ohne `.n` liefert der IPMS beim Lesen `ERROR`, deshalb lehnt die Manifestprüfung das ab.
8. **Virtuelle Master (`IPV…`):** werden unterstützt. Ihr Zykluszähler ändert sich nur bei Schreibzugriffen, deshalb gilt ein virtueller Master als online, solange der IPMS Daten liefert.

## Beispielmanifest & Tests

Ein vollständiges Beispielmanifest mit allen unterstützten Plattformen liegt unter
[examples/anlage.example.yaml](examples/anlage.example.yaml).

Tests ausführen (Python 3.13):

```bash
pip install -r requirements-test.txt
python -m pytest -q
```

Die Tests nutzen `pytest-homeassistant-custom-component` und starten eine echte
Home-Assistant-Instanz gegen einen zustandsbehafteten Mock-IPMS-Server
([tests/ipms_mock.py](tests/ipms_mock.py)), der `jsonpooldata` und
`ajaxcmdproxy` im Originalformat nachbildet. Abgedeckt sind Config- und
Options-Flow, Setup aller Plattformen, Polling, Befehle, Server- und
Master-Ausfall sowie Enable-/Fault-Merker. Mit `requirements-test-min.txt`
laufen dieselben Tests gegen die Mindestversion Home Assistant 2025.8.

GitHub Actions führt bei jedem Push und Pull Request die Tests (aktuelle und
Mindestversion), `hassfest` und die HACS-Validierung aus.
<!-- ha-marketplace:exclude-end -->

## Hinweise KI-Nutzung
Die Integration wurde mithilfe von GitHub Copilot entwickelt. 