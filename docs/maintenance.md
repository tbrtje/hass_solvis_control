# Wartung, Diagnose und Schreibbestätigung

## Laufzeit und Abhängigkeiten

Die Integration nutzt ab **Home Assistant 2026.12** die gemeinsame
Modbus-Verbindung aus Core (`dependencies: ["modbus"]`,
`homeassistant.components.modbus.async_get_unit` für das laufende Polling und
`async_get_temporary_unit` für die Scan-Aktion) mit Unit-ID `1`. Im Manifest wird
daher kein eigenes `pymodbus`-Paket mehr verlangt.

Das eigenständige CLI-Werkzeug `tools/register_inventory.py` nutzt weiterhin
`pymodbus>=3.11.1,<4`; diese Abhängigkeit verbleibt deshalb in
`requirements.txt` für Entwicklung und Tests.

Die frühere ARP-/MAC-Suche und die separate Hilfsfunktion zum Lesen einzelner
Register hatten keine produktiven Aufrufer mehr. Sie sind mitsamt der nur dafür
benötigten Scapy-Abhängigkeit entfernt.

## Lebenszyklus der Verbindung

Die TCP-Verbindung wird von Home Assistant Core verwaltet und mit anderen
Modbus-Integrationen für denselben Host/Port geteilt. Beim Einrichten registriert
`async_get_unit` einen Entlade-Callback (`async_on_unload`), der die Nutzung
beim Entladen oder bei einem fehlgeschlagenen Setup wieder freigibt.
Unvollständige Laufzeitdaten in `hass.data` werden dabei entfernt.

Beim Entladen werden zuerst die HA-Plattformen entladen. Schlägt das fehl, bleiben
die Laufzeitdaten für die weiterhin geladenen Entitäten erhalten.

Werden Verbindungs- oder Abfrageeinstellungen im Optionsdialog geändert, während
die Integration nicht geladen ist (etwa im Zustand `SETUP_RETRY` nach einer
IP-Änderung), speichert der Optionsfluss die neuen Werte direkt in `entry.data`
und plant ein sofortiges Neuladen. Zusätzlich übernimmt `async_setup_entry`
offene `entry.options`, bevor die Modbus-Verbindung aufgebaut wird.

## Diagnose ohne zusätzliche Registerabfragen

Der Diagnose-Download verwendet ausschließlich den vorhandenen Coordinator-Datenstand.
Er öffnet keine Verbindung und liest keine Register erneut. Er enthält:

- Verbindungszustand und Ergebnis der letzten Coordinator-Aktualisierung,
- den letzten Coordinator-Fehler, falls vorhanden,
- Registeradresse, Registertyp, Wortanzahl, Einheit, Skalierung und Abfragegruppe,
- die zuletzt vorhandenen dekodierten Werte und Fehlerzähler je Register,
- die Information, ob ein Register derzeit von aktiven Entitäten benötigt wird.

Mehrwort-Werte bleiben vollständig erhalten: die Controllerzeit als dekodierter
32-Bit-Wert, Wochenplan-Blöcke als Liste aller Wörter. Host und Anlagenname aus den
Konfigurationsdaten werden im Export geschwärzt. Ohne geladenen Coordinator meldet
der Export `loaded: false`.

Die Werte sind ein **zwischengespeicherter Datenstand**, keine neue Messung beim
Download. Für gezielte frische Rohdaten gibt es weiterhin die ausdrückliche
[Modbus-Scan-Aktion](modbus-scan.md).

## Bestätigung von Schreibzugriffen

Zahlen, Auswahllisten und Schalter nutzen denselben Schreibpfad:

1. Den skalierten Wert als ein Registerwort an den SC3 senden.
2. Eine fehlende oder ablehnende Antwort als Fehler an Home Assistant weitergeben.
3. Nach erfolgreicher Antwort ausschließlich das betroffene Register zurücklesen.
4. Den tatsächlich gelesenen Wert an alle aktiven Entitäten veröffentlichen, die
   dieselbe Registeradresse und denselben Registertyp verwenden.

Die Anzeige wartet damit nicht bis zur nächsten regulären Abfrage einer langsamen
Gruppe. Ein Wert wird nicht allein aufgrund des gesendeten Befehls als übernommen
angezeigt. Wenn der SC3 einen anderen Wert zurückliefert, erscheint dieser Wert.

Scheitert die Bestätigung nach erfolgreichem Senden, erhält Home Assistant einen
entsprechenden Fehler. Der Schreibbefehl wird nicht durch die Integration erneut
gesendet. Die nächste reguläre Abfrage versucht das Rücklesen dieses Registers
erneut, ohne auf das langsame Intervall zu warten. Fehlerzählung und Verfügbarkeit
folgen weiter den [bestehenden Regeln](polling.md).

Ein gemeinsamer Zugriffsschutz hält einen regulären Pollzyklus und die Sequenz aus
Schreiben und Rücklesen auseinander. Dadurch kann ein älterer Poll-Datenstand die
gerade bestätigte Änderung nicht überschreiben. Eine einzelne Bestätigung setzt
auch keinen noch bestehenden Coordinator-Fehler für die gesamte Anlage zurück.

## Gemeinsame Registerdefinitionen

`registers.py` definiert unveränderliche `ModbusFieldConfig`-Datensätze sowie
`EntityType`, `RegisterType`, `PollingGroup` und `DataType`. Registerkatalog,
Entitätserstellung, Coordinator und Dokumentationsgenerator verwenden diese Typen.
Die Entitätserstellung hängt nicht mehr vom Klassennamen als Text ab.

Der Katalog bleibt in `const.py`. Namen, Adressen, Skalierungen und vorhandene
Unique-IDs bleiben erhalten; das gilt auch für historische interne Namen wie S6.
Unbenutzte Entitätsparameter für eine zweite Datenverarbeitung oder eigene
Abfragesteuerung sind entfernt. Beides gehört zum Coordinator.

## Firmwareanzeige

Die beiden Firmware-Entitäten zeigen die installierte Version an, wenn das
jeweilige Modbus-Register (32770 für SC3, 32771 für NBG) sie meldet. Ohne eine
passende Release-Quelle bleibt der Update-Status in Home Assistant „unbekannt“.
Bei einem Registerwert von `0` bleibt auch die installierte Version leer.
