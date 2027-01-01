# MeshCore in Matrix einrichten

Die Bridge verbindet **ein lokales Matrix-Konto** mit einem **ThinkNode M7 als TCP-Companion** (Firmware 1.19.0). Sie legt einen privaten Space, eine Steuerung, Kanalräume und Direktchats an. Standardmäßig hört sie nur mit, holt dabei aber bereits die wartenden Nachrichten vom M7 ab.

## Vor dem ersten Start

- Du brauchst einen eigenen Bot ohne Adminrechte und eine frische Gerätesitzung für diesen Bot. Verwende niemals dein persönliches Token. [So bekommst du die Bot-Sitzung](OPERATIONS.md#bot-session).
- Halte die vollständige **öffentliche** Gerätekennung des M7 bereit (64 Hex-Zeichen). Den privaten Schlüssel und die Kanalschlüssel brauchst du nicht. Schließe vor dem Start die MeshCore-App. Der M7 erlaubt nur eine TCP-Verbindung.
- Für die folgenden Befehle brauchst du Linux, Docker Compose v2 und Python ab 3.11. Sie gehen von Docker ohne UID-Umsetzung aus.

```sh
git clone --branch v0.1.0 --depth 1 https://github.com/AdriSchmi/meshcore-matrix-bridge.git
cd meshcore-matrix-bridge
python3 -m meshbridge.setup
sudo chown -R 991:991 ../meshcore-runtime/config ../meshcore-runtime/state
docker compose pull
docker compose run --rm --no-deps meshcore check
docker compose up -d
docker compose ps
```

Für einen eigenen virtuellen Matrix-Absender pro Funkname und Kanal wählst du **statt** der normalen Einrichtung `python3 -m meshbridge.setup --senders`. Installiere dafür vor dem Start die [separate Registrierung in Synapse](OPERATIONS.md#virtual-senders). Im normalen Modus reicht der Bot. Wenn die Registry eine Anmeldung verlangt, nutze das [öffentliche Release-Archiv](../README.md#install-without-a-registry-login).

Die Einrichtung schreibt nur in `../meshcore-runtime/`, also neben das Repository. Schütze das gesamte Verzeichnis. Ein Zugriff darauf kann Zugriff auf Nachrichten und Funkversand ermöglichen. Kopiere es nicht in den Checkout.

## Bedienung

Nimm die Einladungen in Matrix einzeln an. Schreibe im Raum **MeshCore · Steuerung** `!status`. Dort wird kein Text als Funknachricht gesendet. `!kontakte` zeigt verfügbare Kontakte. `!dm 1` öffnet den ersten Kontakt, ohne etwas zu senden. Für die App: `!pause`, Bestätigung abwarten, App benutzen, App vollständig trennen und erst dann `!weiter` senden.

Um den Funkversand freizugeben, stoppe die Bridge und ändere in `../meshcore-runtime/config/config.json` den Wert `allow_tx` auf `true`. Achte auf Eigentümer und Modus `0600`. Starte die Bridge wieder. **Eine Nachricht im Kanalraum kann jetzt öffentlich über Funk gesendet werden.** Die Matrix-Verschlüsselung endet an der Bridge. Funknamen sind nicht verifiziert.

Kanal: 152 UTF-8-Bytes. Direktchat: 160 UTF-8-Bytes. Mindestens fünf Sekunden Abstand. Anhänge, Änderungen und mehrzeilige Texte werden nicht übertragen. Bei unklarer Zustellung sendet die Bridge nicht automatisch erneut.

Vor Updates die Bridge anhalten und Konfiguration, Schlüssel und Zustand gemeinsam verschlüsselt sichern. [Betrieb und Fehlersuche](OPERATIONS.md) · [Sicherheit](../SECURITY.md)
