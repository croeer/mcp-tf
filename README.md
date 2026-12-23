# Kleine Auszeit · Amelia MCP auf AWS

Zwei rein lesende Werkzeuge für ChatGPT. Die Lambda verarbeitet die Amelia-Antworten im Speicher. Sie gibt keine Teilnehmerlisten, Kundendaten, internen Notizen oder Buchungs-IDs aus.

- `get_slot_occupancy(start, days)` zählt je bestätigtem Termin die bestätigten Buchungen und summiert deren Personen. Zwei Buchungen über 9 und 2 Personen ergeben 2 Gruppen und 11 Gäste.
- `get_event_statistics(start, days)` liefert je sichtbarer, nicht abgesagter Veranstaltung den Namen, die Termine im Zeitraum und die Zahl der belegten Plätze. Amelia zählt dabei **bestätigte und ausstehende** Buchungen zusammen. Stornierungen und Warteliste zählen nicht mit.

## Zeitraum abfragen

`start` ist der erste Termintag im Format `JJJJ-MM-TT` (Standard heute in Europe/Berlin). `days` zählt ab diesem Tag einschließlich (Standard 1, maximal 90). Der Start kann beliebig weit zurückliegen. Der letzte Tag darf höchstens 89 Tage in der Zukunft liegen. Ein Zeitraum darf auch gestern, heute und morgen umfassen.

Beispiel für November 2026 mit `{"start": "2026-11-01", "days": 30}` in ChatGPT:

> Wie viele bestätigte Gruppen und Gäste gab es im November 2026 je Malslot? Markiere fehlende Daten als unbekannt.

Für Malslots zählt der Terminbeginn. Beide Werkzeuge zeigen den aktuellen Buchungsstand in Amelia. Frühere Buchungsstände und die tatsächliche Anwesenheit lassen sich daraus nicht rekonstruieren.

### Veranstaltungen

> Welche Workshops fanden im November 2026 statt und wie viele Plätze waren jeweils belegt? Zeige auch Veranstaltungen ohne Buchungen.

Aufruf von `get_event_statistics` mit `{"start": "2026-11-01", "days": 30}`. Beispiel mit fiktiven Daten:

```json
{
  "timezone": "Europe/Berlin",
  "events": [
    {
      "name": "Töpferkurs",
      "periods": [
        {"start": "2026-11-06T15:00:00", "end": "2026-11-06T17:00:00"},
        {"start": "2026-11-13T15:00:00", "end": "2026-11-13T17:00:00"}
      ],
      "persons": 12
    }
  ]
}
```

Ein Event erscheint einmal, sobald mindestens ein Termin den Zeitraum überschneidet. `periods` enthält nur diese Termine mit ihren vollständigen Uhrzeiten. `persons` gilt für das ganze Event, hier also 12 Personen. Getrennt buchbare Veranstaltungen mit gleichem Namen bleiben getrennt. Bei null belegten Plätzen steht `persons: 0` im Ergebnis. Eine leere Liste `events: []` bedeutet, dass Amelia keine passenden sichtbaren Veranstaltungen geliefert hat.

Die Eventabfrage nutzt das aggregierte Feld `bookedSpots` von `amelia-list-events` (Amelia 9.12). Sie ruft keine einzelnen Eventbuchungen ab. Der WordPress-Nutzer braucht Leserechte für Events. Ausgeblendete Veranstaltungen fehlen in dieser Liste. Die Zeitangaben setzen die WordPress-Zeitzone `Europe/Berlin` und die deaktivierte Anzeige in der Kundenzeitzone (`showClientTimeZone=false`) voraus.

## Deployment im Kreativcafe-Produktivkonto

Der Terragrunt-Stack liegt im AWS-Repository unter `aws-kreativcafe/eu-central-1/prod/kcka-mcp`. Er verwendet die Kontobeschränkung auf `263750417245`, den verschlüsselten S3-State und die DynamoDB-Sperre aus `root.hcl`. Der State enthält das Cognito-Client-Secret. Die WordPress-Zugangsdaten werden separat als SSM-Parameter eingerichtet.

Die Lambda verwendet `WP_HOST` als Ziel für HTTPS-Anfragen an WordPress. Terragrunt setzt standardmäßig `buchung.kreativcafe-kleineauszeit.de`. Für eine andere WordPress-Instanz bei Plan und Apply den reinen Hostnamen setzen, z. B. mit `export WP_HOST=wordpress.example.org`.

Die folgenden Befehle im Ordner mit dieser README starten. Die lokalen Checkouts `aws` und `kreativcafe` liegen wie im Workspace nebeneinander. Benötigt werden OpenTofu 1.6+ (lokal 1.10.5), Terragrunt (lokal 0.84.1), Python 3.10+ mit Zeitzonendaten, curl und AWS CLI v2.

```bash
umask 077
export AWS_PROFILE=aws-kreativcafe AWS_REGION=eu-central-1
export TG_TF_PATH="$(command -v tofu)"
MCP_DIR="$PWD"
python3 -m unittest -v
cd "$MCP_DIR/../../../aws/aws-kreativcafe/eu-central-1/prod/kcka-mcp"
aws sso login --profile "$AWS_PROFILE"
aws sts get-caller-identity --query Account --output text
terragrunt init
terragrunt validate
terragrunt plan
```

Die Kontoausgabe muss `263750417245` sein. Bei einem neuen Stack nach Prüfung des Plans im selben Verzeichnis `terragrunt apply` ausführen. Für spätere Änderungen am lokalen Modul bei Bedarf mit `terragrunt plan --source-update` die Kopie im Terragrunt-Cache aktualisieren. Die Namensvorgabe unterstützt einen Stack pro Konto und Region.

### Übernahme eines bereits ausgerollten Stacks

Falls der Stack bereits mit lokalem State läuft, zuerst den bisherigen State sichern und in den vorgesehenen S3-State migrieren. Vor dem Apply mit `terragrunt state list` prüfen, dass der Produktions-Stack die bestehenden Ressourcen kennt. Ein Plan, der den bestehenden Cognito-Pool erneut anlegen will, weist auf einen falschen oder leeren State hin.

Die Zugangsdaten vor dem ersten Apply mit dem bisherigen Output `secret_arn` aus dem alten State übernehmen. Im bisherigen Stack-Verzeichnis mit demselben Konto und derselben Region ausführen. Der Befehl legt den Parameter an und bricht bei einem bereits vorhandenen Parameter ab.

```bash
set -o pipefail
aws secretsmanager get-secret-value --secret-id "$(terragrunt output -raw secret_arn)" \
  --query SecretString --output text | aws ssm put-parameter \
  --name /kleine-auszeit-mcp/wordpress --type SecureString --tier Standard \
  --value file:///dev/stdin
```

Der anschließende Apply stellt die Lambda auf SSM um und plant die Löschung des bisherigen Secrets mit der Wiederherstellungsfrist von Secrets Manager. Danach die Belegungsabfrage testen.

## Zugang einrichten

1. In WordPress möglichst einen separaten Nutzer mit minimalen Amelia-Leserechten anlegen. Er benötigt Zugriff auf alle relevanten Termine. Ein eigenes Anwendungspasswort erzeugen. Das Skript fragt beides lokal ab und schreibt ein JSON-Objekt mit `username` und `password` in den Standard-`SecureString` unter `/kleine-auszeit-mcp/wordpress`. Die Verschlüsselung verwendet den AWS-verwalteten Schlüssel `alias/aws/ssm`. Bei Rotation denselben Befehl erneut ausführen. Nach einer Übernahme des bisherigen Secrets entfällt dieser Schritt.
2. In der zweiten Zeile die eigene Mailadresse einsetzen. Cognito verschickt eine Einladung mit temporärem Passwort. Nur eigene vertrauenswürdige Nutzer einladen. Alle haben dieselbe Sicht.
3. Der letzte Befehl zeigt die öffentlichen Discovery-Daten sowie Client-ID und vertrauliches Secret im lokalen Terminal. Keine Screenshots teilen.

Im Produktions-Stack-Verzeichnis nach dem Apply ausführen.

```bash
bash "$MCP_DIR/setup.sh" secret
bash "$MCP_DIR/setup.sh" invite deine-adresse@example.org
bash "$MCP_DIR/setup.sh" connect
```

Standardparameter und API-Aufrufe bei Standarddurchsatz sind in Parameter Store kostenlos. Für KMS-Anfragen und die übrigen AWS-Dienste können Kosten entstehen. [AWS Systems Manager Pricing](https://aws.amazon.com/systems-manager/pricing/) · [AWS KMS Pricing](https://aws.amazon.com/kms/pricing/)

## In ChatGPT verbinden

Unter Plugins einen eigenen MCP-Server hinzufügen. Die ausgegebene HTTPS-URL inklusive /mcp verwenden, OAuth mit statischer Client-ID und Secret wählen. Falls abgefragt, Scope `amelia/occupancy` verwenden. Kein DCR. Die von ChatGPT angezeigte Callback-URL exakt vergleichen. Die Voreinstellung in terragrunt.hcl ist die stabile URL als Startwert. Bei einer individuellen URL diese vor dem Login übernehmen. Beispiel mit Platzhalter:

```bash
export CHATGPT_CALLBACK='https://chatgpt.com/connector/oauth/DEINE_CALLBACK_ID'
terragrunt plan
terragrunt apply
```

Diesen Wert auch bei künftigen Läufen setzen oder den Default in terragrunt.hcl dauerhaft ersetzen. Danach erneut verbinden, mit Cognito anmelden und temporäres Passwort ändern. Bei fehlender Callback-Anzeige die im Anmeldeversuch übergebene redirect_uri lokal prüfen. Keine Wildcards eintragen.

Erster Test im Chat mit aktiviertem Plugin:

> Wie viele bestätigte Gruppen und Gäste haben wir morgen je Termin? Nenne die Service-ID und markiere fehlende Daten als unbekannt.

Mit dem Amelia-Backend vergleichen. Als Negativtest ohne Token muss der folgende Aufruf HTTP 401 liefern:

```bash
curl -i -X POST "$(terragrunt output -raw mcp_url)" -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Grenzen und Fehlersuche

- Keine Zahlungen, Kapazitätsberechnung oder freien Zeiten. Die Terminabfrage enthält auch andere Services wie private Feiern. Die Gruppenzahl entspricht der Buchungszahl.
- Die Lambda übergibt auf jeder Seite den ersten und letzten Tag einschließlich als `dates` an Amelia und prüft den Zeitraum zusätzlich lokal. Maximal zehn Seiten à 25 Termine oder Events. Bei doppelten IDs, unvollständigen Seiten oder mehr als 250 Einträgen schlägt die Abfrage fehl. Bei zu vielen Einträgen den Zeitraum aufteilen. Mehrtägige Veranstaltungen können dann in mehreren Abfragen erscheinen. Keine konsistente Momentaufnahme bei parallelen Buchungen garantiert.
- ChatGPT zu AWS: zustandsloses Streamable HTTP mit JSON-Antworten. API Gateway prüft JWT und Scope, Lambda zusätzlich Client-ID und Token-Typ. Nur die beiden Discovery-Dokumente sind öffentlich lesbar. GET /mcp ergibt 405. Der Gateway kann bei 401 einen generischen Bearer-Challenge senden. Clients müssen dann die öffentlichen Well-known-Pfade verwenden. Die OAuth-Metadaten an der API verweisen auf Cognitos Authorize- und Token-Endpunkte mit PKCE S256. Der JWT-Issuer bleibt der Cognito-Pool. Die Live-Kompatibilität der Discovery, Callback-URL und Token-Erneuerung mit ChatGPT ist noch offen.
- AWS zu Amelia: WordPress Application Password über HTTPS. Nach der Initialisierung erlaubt der Server ausschließlich die fest vorgegebenen Aufrufe `amelia-list-appointments` und `amelia-list-events`. Die Beschränkung gilt für diesen Endpunkt. Wer das WordPress-Secret lesen kann, hat die Rechte des WordPress-Nutzers.
- Bei Fehlern zuerst SSM-Parameter, Benutzerrechte, Zeitzone und CloudWatch-Loggruppe /aws/lambda/kleine-auszeit-mcp prüfen. Die Lambda protokolliert nur die Fehlerklasse. Timeout 28 Sekunden. Bei langsamer WordPress-Antwort kann eine Abfrage abbrechen.
- Lokal geprüft wurden synthetische Antworten, Rechte, Pagination und Filter. Die Live-Prüfung mit WordPress und ChatGPT erfolgt nach dem Deployment.

## Rückbau

Plugin in ChatGPT trennen und Anwendungspasswort in WordPress widerrufen. Im selben Ordner und AWS-Profil `terragrunt plan -destroy` prüfen, anschließend `terragrunt destroy`. Der Cognito-Pool samt Nutzern wird gelöscht. Den über das Setup-Skript verwalteten Parameter anschließend im selben Konto mit `aws ssm delete-parameter --name /kleine-auszeit-mcp/wordpress --region eu-central-1` löschen.

[OpenAI OAuth](https://developers.openai.com/apps-sdk/build/auth/) · [Amelia MCP](https://wpamelia.com/documentation/connect-ai-assistant-mcp/) · [Cognito](https://docs.aws.amazon.com/cognito/latest/developerguide/authorization-endpoint.html)
