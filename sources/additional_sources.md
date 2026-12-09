# Aufgabenbeschreibung: Verbesserung und Dokumentation der europäischen CH₄- und H₂-Netztopologien

**Zieltermin:** 18.11.2026 | **Schwerpunkt:** Länder außerhalb Deutschlands

**Kernziel:** Die bestehenden europäischen Erdgas- und Wasserstofftopologien sollen nicht neu aufgebaut, sondern systematisch geprüft, mit besseren Primärdaten verbessert und vor allem vollständig nachvollziehbar dokumentiert werden. Jede Prüfung und jede Änderung muss später reproduzierbar sein.

---

## 1. Ziel und erwartetes Ergebnis

Bis zum 18.11. sollen die beiden bereitgestellten XML-Netztopologien – eine europäische CH₄-/Erdgastopologie und eine H₂-Topologie – fachlich verbessert und in einem belastbaren, nachvollziehbaren Stand übergeben werden. Im Vordergrund stehen die Länder außerhalb Deutschlands, da die deutsche Datengrundlage bereits vergleichsweise gut ist.

Die Arbeit besteht ausdrücklich aus zwei gleichwertigen Teilen:
1. der fachlichen Prüfung und Verbesserung der Topologien und
2. der sauberen Dokumentation der Recherche, der verwendeten Quellen, aller Änderungen, bestätigten Bestandswerte, Annahmen und verbleibenden Datenlücken.

Die Dokumentation ist ein zentrales Arbeitsergebnis und keine nachgelagerte Zusatzaufgabe.

Es ist nicht erforderlich, für jedes Attribut einen vermeintlich exakten Wert zu erzeugen. Wenn nach systematischer Recherche keine bessere belastbare Information verfügbar ist, bleibt der bestehende Wert bestehen. Entscheidend ist dann, dass dokumentiert wird, welche Quellen geprüft wurden und warum keine Änderung vorgenommen wurde.

---

## 2. Bereitgestellte Arbeitsgrundlagen

* Zwei XML-Dateien mit den bestehenden europäischen CH₄- und H₂-Netztopologien. Diese Dateien sind die zu prüfenden und zu verbessernden Zieltopologien.
* `EU_CH4_nodes.xlsx` als bestehende Knotengrundlage für die Erdgasmodellierung.
* TYNDP 2024 Annex A / Projektlisten als zusätzliche Quelle insbesondere für H₂-Projekte und technische Projektattribute.
* Dokument „Additional Topology Sources“ mit bereits recherchierten länderspezifischen Quellen. Darin sind unter anderem TSO-, Regulierungs- und weitere Quellen für Leitungsverläufe, DN-Werte, Verdichterstationen, Speicher, LNG und weitere Knotentypen zusammengestellt.
* Bestehende ENTSOG-basierte Datengrundlagen und die bisher verwendete H₂ Infrastructure Map.
* Weitere bestehende Projektdateien, Skripte oder Visualisierungen können bei Bedarf als Referenz verwendet werden.

Die vorhandenen Datensätze sind Ausgangspunkt der Prüfung. Ziel ist nicht, bereits erledigte Arbeit zu wiederholen, sondern gezielt dort nachzubessern, wo genauere, aktuellere oder belastbarere Informationen verfügbar sind.

---

## 3. Übergreifende Arbeitsweise und Quellenhierarchie

Die Bearbeitung soll länderweise und strukturiert erfolgen. Für jedes Land ist nachvollziehbar festzuhalten, welche Bestandteile geprüft wurden, welche Quellen verfügbar waren und welche Änderungen daraus resultierten. Deutschland ist vor allem Referenz- und Plausibilitätsfall; der Rechercheaufwand soll auf die übrigen europäischen Länder konzentriert werden.

Bei widersprüchlichen Angaben gilt grundsätzlich folgende Priorisierung:
1. Aktuelle technische Angaben des jeweiligen TSO, Projektentwicklers oder Infrastrukturbetreibers.
2. Nationale Netzentwicklungspläne, Regulierungsbehörden, Ministerien und offizielle Infrastrukturregister.
3. ENTSOG/GIE, TYNDP, EU-/PCI-/PMI-Projektinformationen und vergleichbare offizielle europäische Datensätze.
4. Wissenschaftliche Publikationen und etablierte Fachdatenbanken.
5. Sonstige Sekundärquellen nur ergänzend und mit entsprechend niedrigerer Vertrauensstufe.

Aktualität und technische Detailtiefe sind mit zu bewerten. Eine ältere detaillierte Quelle ist nicht automatisch besser als eine aktuelle offizielle Projektinformation. Bei relevanten Widersprüchen sind beide Angaben zu dokumentieren und die Entscheidung für den verwendeten Wert kurz zu begründen.

---

## 4. Arbeitspaket A – Erdgas-/CH₄-Topologie

### 4.1 Leitungsverläufe und Netzstruktur
Für jedes Land außerhalb Deutschlands ist zunächst zu prüfen, ob neben den bisher verwendeten ENTSOG-Karten bzw. ENTSOG-Daten detailliertere Netzkarten oder Datensätze der jeweiligen Fernleitungsnetzbetreiber, Regulierungsbehörden oder anderer belastbarer Stellen vorliegen.
* Abgleich des bestehenden Leitungsverlaufs mit detaillierteren nationalen/TSO-Quellen.
* Korrektur topologischer Verläufe, wenn die bestehende Route erkennbar vereinfacht, falsch zugeordnet oder unvollständig ist.
* Prüfung von Abzweigungen, Parallelleitungen, Verbindungen zwischen Netzgebieten und grenzüberschreitenden Leitungen.
* Besonderes Augenmerk auf Stellen, an denen der bestehende Modellverlauf aufgrund grober Karteninterpretation oder Aggregation unplausibel erscheint.
* Keine rein kosmetische Geometrieverfeinerung ohne Modellnutzen; Priorität haben topologisch relevante Korrekturen.

### 4.2 Rohrdurchmesser / DN
Die Rohrdurchmesser sind einer der wichtigsten Prüfbereiche. Wo derzeit nur Durchmesserklassen, Klassenmittelwerte oder anderweitig abgeleitete Werte verwendet werden, soll gezielt nach konkreten DN-Werten gesucht werden.
* Originale DN-Werte aus TSO-Unterlagen, technischen Projektbeschreibungen, NDPs oder belastbaren Datenbanken bevorzugen.
* Bestehende DN-Werte bestätigen, wenn eine unabhängige bzw. bessere Quelle denselben Wert stützt.
* Klassen-/Mittelwerte durch konkrete DN-Werte ersetzen, sofern belastbar möglich.
* Bei mehreren Leitungen im selben Korridor darauf achten, ob unterschiedliche Durchmesser vorliegen.
* Wenn kein exakter Wert verfügbar ist, bestehende Herleitung nicht stillschweigend ersetzen; Datenlücke und geprüfte Quellen dokumentieren.

### 4.3 Verdichterstationen
Verdichterstationen sollen systematisch recherchiert und mit der bestehenden Topologie abgeglichen werden.
* Existenz und Name der Station prüfen.
* Position bzw. Koordinaten prüfen; falsch platzierte Stationen verschieben.
* Fehlende relevante Verdichterstationen ergänzen.
* Zuordnung zu den richtigen Leitungen bzw. Netzknoten kontrollieren.
* Wenn ohne unverhältnismäßigen Aufwand verfügbar: zusätzliche technische Angaben wie installierte Leistung, Anzahl der Aggregate oder andere relevante Kenngrößen dokumentieren. Diese Zusatzinformationen sind nachrangig gegenüber korrekter Lage und Netzanbindung.

### 4.4 Knoten – gesonderte Prüfung
Die Knotendaten sind als eigenes Arbeitspaket zu behandeln. Es reicht nicht, nur die Leitungen zu korrigieren. Bestehende Knoten müssen auf Typ, Lage und Netzzuordnung geprüft werden. Insbesondere Infrastrukturknoten sollen sauber mit realen Anlagen gemappt werden.
* Netzknoten/Junctions und relevante Interconnection Points bzw. Grenzübergangspunkte.
* Verdichterstationen.
* Erdgasspeicher / UGS.
* LNG- und relevante Import-/Einspeisepunkte.
* Gaskraftwerke bzw. große gasbasierte Erzeugungsanlagen, soweit im Modell als Knoten geführt.
* Weitere relevante Einspeise-/Ausspeiseknoten entsprechend der bestehenden XML-Struktur.

### 4.5 Erdgasspeicher
Alle in der bestehenden Topologie enthaltenen Erdgasspeicherknoten sollen kontrolliert werden. Zusätzlich ist zu prüfen, ob relevante Speicher fehlen. Ziel ist ein nachvollziehbares Mapping zwischen realer Speicheranlage und Modellknoten.
* Name, Standort/Koordinaten und Betreiber prüfen.
* Zuordnung zum richtigen Netzknoten bzw. zur richtigen Leitung prüfen.
* Bestehende Doppelungen oder Fehlzuordnungen identifizieren.
* GIE/AGSI bzw. GIE Storage Database, TSO-Daten, nationale Register und Regulierungsdaten als zentrale Quellen verwenden.
* Wo sinnvoll verfügbare Zusatzattribute wie Arbeitsgasvolumen sowie Ein-/Ausspeicherleistung dokumentieren; Fokus bleibt jedoch auf korrektem Mapping.

### 4.6 Gaskraftwerke
Auch alle vorhandenen Kraftwerksknoten sind zu kontrollieren. Auf Basis der bestehenden Topologie soll ein Mapping der realen Kraftwerke auf die Modellknoten erstellt bzw. überprüft werden.
* Für Deutschland kann das Marktstammdatenregister als zentrale Referenz dienen.
* Für andere Länder sind nationale Kraftwerksregister, ENTSO-E Transparency Platform, Regulierungs-/Ministeriumsdaten und – wo erforderlich – ergänzende etablierte Kraftwerksdatenbanken zu prüfen.
* Anlagenname, Standort, Brennstoff bzw. Gasbezug und Zuordnung zum Netz-/Modellknoten prüfen.
* Fehlende oder offensichtlich falsch zugeordnete Anlagen korrigieren, sofern die Zuordnung mit vertretbarer Sicherheit möglich ist.
* Bei räumlich nicht eindeutig zuordenbaren Anlagen Unsicherheit dokumentieren und keine Scheingenauigkeit erzeugen.

---

## 5. Arbeitspaket B – H₂-Topologie

Für die H₂-Topologie ist grundsätzlich analog vorzugehen, jedoch mit stärkerem Fokus auf projektbezogene Primärquellen, korrekte Rohrdurchmesser und die Unterscheidung zwischen Neubau und Umwidmung bestehender Erdgasleitungen. Auch hier liegt die Priorität auf Ländern außerhalb Deutschlands.

### 5.1 Leitungsverlauf und Projektzuordnung
* Bestehende H₂-Routen projektweise prüfen und mit H₂ Infrastructure Map, TYNDP, European Hydrogen Backbone, nationalen H₂-Netzentwicklungsplänen sowie TSO-/Projektseiten abgleichen.
* Projektgrenzen und Teilabschnitte möglichst genau nachvollziehen.
* Fehlende, falsch zugeordnete oder topologisch unplausible Abschnitte korrigieren, sofern belastbare Informationen vorliegen.
* Bei unterschiedlichen Planungsständen den aktuellen belastbaren Projektstand verwenden und Quelle/Stand dokumentieren.

### 5.2 Durchmesser
Die korrekten DN-Werte haben bei H₂ besonders hohe Priorität. Vorhandene Durchmesserklassen und Mittelwerte sollen möglichst durch konkrete Projektwerte ersetzt werden.
* TYNDP-Projektdaten als wichtigen Ausgangspunkt nutzen, da dort für zahlreiche H₂-Transportprojekte technische Attribute wie Nominal Diameter, Länge, Inbetriebnahmejahr und New/Repurposed hinterlegt sind.
* Werte möglichst mit Projekt-/TSO-Primärquellen plausibilisieren.
* Bei unterschiedlichen DN innerhalb eines Projekts Projektabschnitte entsprechend differenzieren, sofern dies aus den Quellen hervorgeht.
* Bei nicht öffentlich verfügbaren DN-Werten bestehende Werte beibehalten und die Datenlücke dokumentieren.

### 5.3 Neubau vs. Umwidmung
Dies ist neben den DN-Werten der zentrale H₂-Prüfschritt. Die Zuordnung „Neubau“, „Umwidmung“ und insbesondere gemischte Projekte soll so weit wie möglich präzisiert werden.
* Projektangaben aus H₂ Infrastructure Map, TYNDP, European Hydrogen Backbone, PCI/PMI-Unterlagen, nationalen NDPs und TSO-Seiten prüfen.
* Bei Projekten, die als „new and converted“, „new/repurposed“ oder ähnlich gemischt gekennzeichnet sind, nicht bei der groben Projektklassifikation stehen bleiben.
* H₂-Projektverlauf räumlich und technisch mit der bestehenden CH₄-Topologie abgleichen.
* Prüfen, welche bestehenden CH₄-Leitungen plausibel für eine Umwidmung vorgesehen sind und welche Abschnitte tatsächlich neu gebaut werden sollen.
* Wo möglich, gemischte Projekte in einzelne Neubau- und Umwidmungsabschnitte aufteilen und die entsprechenden DN-Werte aus der CH₄-Topologie bzw. Projektquelle verifizieren.
* Wenn die genaue Aufteilung öffentlich nicht belastbar bestimmbar ist, gemischte Klassifikation beibehalten und Unsicherheit dokumentieren.

### 5.4 H₂-Knoten und weitere Infrastruktur
Die Knotenstruktur der H₂-Topologie ist ebenfalls auf Plausibilität zu prüfen. Priorität haben Knoten, die für die Transporttopologie oder das Mapping von Projekten wesentlich sind. Speicher-, Import-/Terminal-, Elektrolyseur- oder andere Projektinformationen aus TYNDP und offiziellen Projektquellen können zur Plausibilisierung und Zuordnung genutzt werden, soweit sie für die vorhandene XML-Struktur relevant sind.

---

## 6. Empfohlene zusätzliche Quellen

Neben den bereits bereitgestellten Quellen sollen insbesondere folgende Quellenklassen systematisch geprüft werden:
* Webseiten, Netzpläne, GIS-Angebote und Netzentwicklungspläne der nationalen Transmission System Operators (TSOs).
* Nationale Regulierungsbehörden und Energieministerien.
* ENTSOG Transparency Platform, ENTSOG System Development Maps, TYNDP und – soweit hilfreich – regionale GRIPs.
* GIE-Datenbanken, insbesondere AGSI/Storage Database sowie LNG-/ALSI-Daten für Speicher und LNG-Infrastruktur.
* ENTSO-E Transparency Platform und nationale Register für Kraftwerksstandorte außerhalb Deutschlands.
* European Hydrogen Backbone und Primärquellen der jeweils beteiligten Netzbetreiber.
* European Hydrogen Infrastructure Map / European Hydrogen Observatory.
* EU PCI/PMI-Listen, CEF/CINEA-Projektinformationen und weitere offizielle EU-Projektdokumente.
* Global Energy Monitor nur ergänzend, insbesondere wenn Primärquellen fehlen oder zur Gegenprüfung.
* Wissenschaftliche Publikationen nur dort, wo sie zusätzliche technische Daten oder nachvollziehbare Topologiedatensätze liefern.

---

## 7. Verbindlicher Dokumentationsstandard

Die Dokumentation ist parallel zur Recherche zu führen und darf nicht erst am Ende rekonstruiert werden. Jede relevante Prüfung soll nachvollziehbar sein. Es sollen sowohl Änderungen als auch bestätigte Bestandswerte und erfolglose Recherchen dokumentiert werden.

### 7.1 Änderungs-/Prüflog

Für jedes geprüfte relevante Objekt bzw. Attribut soll mindestens folgendes Schema verwendet werden:

| Feld | Inhalt |
| :--- | :--- |
| **Object_ID** | Eindeutige ID aus der Topologie |
| **Land** | Land des Objekts |
| **Objekttyp** | z. B. Pipeline, Knoten, Verdichter, Speicher, Kraftwerk |
| **Attribut** | z. B. DN, Koordinate, Route, New/Repurposed |
| **Alter Wert** | Wert vor Prüfung |
| **Neuer Wert** | Wert nach Prüfung; identisch, falls bestätigt |
| **Prüfergebnis** | bestätigt / geändert / keine bessere Information / offen |
| **Quelle** | konkrete Quelle inkl. URL bzw. Dokumenttitel |
| **Stand/Datum** | Stand der Quelle und Abrufdatum |
| **Fundstelle** | Seite, Tabelle, Karte, Abschnitt oder Projekt-ID |
| **Begründung** | kurze Begründung für Änderung oder Beibehaltung |
| **Confidence** | A / B / C gemäß Definition unten |

### 7.2 Qualitäts-/Confidence-Klassen

* **A** – direkt durch aktuelle bzw. belastbare Primärquelle belegt (z. B. TSO, Projektbetreiber, offizieller NDP/Regulator).
* **B** – indirekt bzw. durch mehrere belastbare Quellen abgeleitet oder räumlich/technisch eindeutig plausibilisiert.
* **C** – bestehender Modellwert, Klassenwert, Annahme oder unsichere Zuordnung, weil keine bessere öffentliche Information verfügbar ist.

### 7.3 Länderübersicht / Tracking

Zusätzlich zum Detail-Log soll eine kompakte Country Tracking Matrix geführt werden. Sie dient zur Vollständigkeitskontrolle und später für die Präsentation.

| Land | CH₄ Route/DN | CH₄ Knoten | H₂ Route/DN | New/Repurposed | Status / Lücken |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Beispiel** | geprüft | Speicher offen | geprüft | teilweise | DN für 2 Segmente nicht öffentlich |

---

## 8. Priorisierung bei begrenzter Zeit

Die Aufgabe ist europaweit umfangreich. Vollständigkeit bedeutet deshalb nicht, dass jede denkbare Zusatzinformation recherchiert werden muss. Die Arbeit ist nach Modellrelevanz zu priorisieren:
1. Leitungsverlauf / korrekte Netztopologie und konkrete DN-Werte.
2. Bei H₂: belastbare Zuordnung Neubau vs. Umwidmung, insbesondere Auflösung gemischter Projekte.
3. Verdichterstationen und deren korrekte Lage/Netzanbindung.
4. Erdgasspeicher und korrektes Mapping auf Modellknoten.
5. Gaskraftwerke und korrektes Mapping auf Modellknoten.
6. Weitere Knoten und technische Zusatzattribute.

Lieber sollen relevante Länder und Objekte sauber geprüft und dokumentiert werden, als Europa nur oberflächlich abzudecken. Offene Datenlücken sind ausdrücklich zulässig, sofern die Recherche nachvollziehbar dokumentiert ist.

---

## 9. Qualitätskontrolle der XML-Topologien

Änderungen an den XML-Dateien müssen so vorgenommen werden, dass die Dateien weiterhin technisch konsistent und im bestehenden Workflow nutzbar bleiben. Vor Übergabe sind mindestens folgende Punkte zu prüfen:
* XML-Struktur und bestehende IDs/Referenzen nicht unbeabsichtigt beschädigen.
* Keine verwaisten Leitungsenden oder unbeabsichtigten Doppelungen durch Änderungen erzeugen.
* Bei verschobenen/neu eingefügten Knoten die zugehörigen Leitungsverbindungen kontrollieren.
* Bei Segmentierung von Leitungen oder H₂-Projekten sicherstellen, dass Attribute korrekt auf die neuen Teilabschnitte übertragen werden.
* Geänderte Topologien nach Möglichkeit mit dem vorhandenen Visualisierungs-/Modellworkflow laden und visuell plausibilisieren.
* Originaldateien unverändert aufbewahren; Änderungen in klar versionierten Arbeits-/Finaldateien durchführen.

---

## 10. Deliverables zum 18.11.2026

* Verbesserte CH₄-XML-Topologie mit allen bis zum Stichtag belastbar identifizierten Änderungen.
* Verbesserte H₂-XML-Topologie mit Schwerpunkt auf korrekten DN-Werten und möglichst genauer Neubau-/Umwidmungszuordnung.
* Vollständiges Änderungs- und Prüfprotokoll mit Quellen, alten/neuen Werten, Begründungen und Confidence-Klassen.
* Country Tracking Matrix als Übersicht über Bearbeitungsstand, Abdeckung und verbleibende Datenlücken.
* Quellenverzeichnis bzw. strukturierte Quellenablage mit den tatsächlich verwendeten Quellen und eindeutiger Zuordnung zu Ländern/Objekten.
* Kurze schriftliche Zusammenfassung der wichtigsten Verbesserungen, verbleibenden Unsicherheiten und Empfehlungen für spätere Weiterarbeit.
* Präsentation der Ergebnisse für JMK.

---

## 11. Anforderungen an die Präsentation für JMK

Die Präsentation soll nicht nur zeigen, dass recherchiert wurde, sondern den konkreten Mehrwert für die Topologien sichtbar machen. Empfohlene Struktur:
1. Ausgangslage und Ziel der Überarbeitung.
2. Vorgehen und verwendete Quellenhierarchie.
3. Abdeckung: welche Länder und Attribute wurden geprüft?
4. Wichtigste Änderungen an der CH₄-Topologie.
5. Wichtigste Änderungen an der H₂-Topologie, insbesondere DN und Neubau/Umwidmung.
6. 3–5 konkrete Vorher-/Nachher-Beispiele, z. B. korrigierter Leitungsverlauf, präzisierter DN, ergänzte/verschobene Verdichterstation, korrigiertes Speicher-/Kraftwerksmapping und aufgelöstes gemischtes H₂-Projekt.
7. Datenqualität und verbleibende Lücken.
8. Empfehlungen für weitere Verbesserungsschritte.

---

## 12. Definition of Done

Die Aufgabe gilt zum 18.11. als erfolgreich abgeschlossen, wenn die Topologien nicht nur sichtbar verbessert wurden, sondern für Dritte nachvollziehbar ist, wie der neue Stand entstanden ist. Insbesondere muss anhand der Dokumentation beantwortbar sein:
* Welche Länder und Infrastrukturtypen wurden tatsächlich geprüft?
* Welche Quellen wurden je Land bzw. Objekt herangezogen?
* Welche Werte oder Geometrien wurden geändert und warum?
* Welche bestehenden Werte wurden bewusst bestätigt?
* Wo wurden keine besseren Informationen gefunden?
* Welche Angaben sind Primärdaten und welche beruhen weiterhin auf Annahmen, Klassen oder Ableitungen?
* Welche offenen Punkte haben die höchste Relevanz für eine spätere Weiterbearbeitung?

Entscheidend ist damit nicht allein die Zahl der vorgenommenen Änderungen, sondern die Kombination aus technischer Verbesserung, Quellenqualität und vollständiger Nachvollziehbarkeit.