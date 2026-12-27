# TERRA — Physically-Based Earth Raytracer

Ein physikalisch basierter WebGL2-Raytracer für fotorealistische Erde-aus-dem-Weltall-Renders mit interaktiver Vorschau, progressivem Offline-Raytracing (bis 4K UHD & 192 SPP) und 4K-Videosequenz-Export.

## Features
- **Physikalische Atmosphäre (Rayleigh + Mie + Ozon)**: Zweistufiges volumetrisches Raymarching für blauen Horizont-Limb, Luftperspektive über Kontinenten und rötliche Dämmerungs-Terminatoren.
- **4K / 8K Satellitentexturen**: Realistische Landmassen, Gebirgsrelief (Normal-Perturbation), Ozean-Sonnenglanz (GGX Microfacet BRDF) und Nachtlichter (Städte).
- **3D-Wolkenschicht mit echten Raytraced-Wolkenschatten**: Schwebende Wolkenschale mit Schattenwurf auf Land/Ozean, Self-Shadowing und Silver-Lining.
- **Raytraced Mond im Hintergrund**: Realistische Mondtextur mit Krater-Relief, Lommel-Seeliger-Regolith-Shading, Mondphasen, Earthshine und Erdschatten (Mondfinsternis).
- **Volumetrische Polarlichter (Aurora Borealis & Australis)**: 3D-raygemarchte Polarlicht-Vorhänge rund um die magnetischen Pole mit animiertem Drift und Grün-zu-Violett-Spektrum.
- **Offline Raytrace-Standbild & 4K-Videosequenzen**:
  - Standbilder bis **3840×2160 (4K)** und **192 SPP** als PNG.
  - Animierte Videosequenzen (*Sonnenaufgang*, *Orbit-Vorbeiflug*, *ISS-Horizontflug*, *Erdrotation + Mond*) Frame-für-Frame raytraced bis **4K** als MP4/WebM.

## Starten
```bash
cd ~/dev/earth-renderer
python3 -m http.server 8765
```
Anschließend im Browser öffnen: `http://localhost:8765`

## PNG-Nachbearbeitung in Originalauflösung

Für den lokalen Cache und Real-ESRGAN den API-Server verwenden:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 server.py 8766
```

Unter `http://localhost:8766` ein Standbild in der gewünschten Auflösung rendern.
Danach stehen **Original-PNG speichern** und **KI-PNG speichern** separat bereit.
Die KI erhält das vollständige PNG nach Tonemapping, ohne vorherige Verkleinerung
oder quadratischen Zuschnitt. Real-ESRGAN verarbeitet es intern mit 2x; anschließend
wird ausschließlich das Ergebnis mit Lanczos auf die ursprünglichen Maße gebracht.
Das Original, die Szene und der Renderpuffer werden dabei nicht verändert.
Die Dateien heißen `terra-raytrace-…png` und `terra-raytrace-…-esrgan.png`.

Voraussetzung ist eine lokal installierte, ausführbare NCNN/Vulkan-Binary unter
`tools/realesrgan/realesrgan-ncnn-vulkan` sowie das Modellpaar
`models/realesr-animevideov3-x2.param` / `.bin` in diesem Verzeichnis.
Für den Ultra-Texturmodus zusätzlich `models/realesrgan-x4plus.param` / `.bin`.
Binary und Gewichte werden nicht mitgeliefert. Installation und Modelle:
[Real-ESRGAN ncnn Vulkan](https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan).
Ohne Backend, Pillow oder Modell bleibt der Originalexport verfügbar; der KI-Knopf
zeigt einen Fehler an. Vollauflösende KI-Verarbeitung kann deutlich länger dauern
als die früheren verkleinerten Textur-Patches (Zeitlimit pro GPU-Auftrag: 10 Minuten).

Auch Texturfilter verwenden jetzt die vollständigen Eingangspatches (normalerweise
2048×2048); ihre Ausgabe bleibt gleich groß. Alte verkleinerte Cacheeinträge werden
durch einen neuen Schlüsselpräfix ausgeschlossen. Asynchrone KI-Ergebnisse wechseln
während der Standbild-Akkumulation nicht mehr die Textur aus.

Der PNG-Cache liegt in `textures/ai_cache/postprocess/`. Sein Schlüssel enthält
Eingabebytes, Binary-/Modellinhalte, Skalierung und Pipeline-Version. Gleichzeitige
identische Anfragen führen nur eine Berechnung aus. „Leeren“ im Textur-Cache löscht
auch diesen Cache; eine automatische Größenbegrenzung gibt es noch nicht.

### Kleiner Vergleichstest

1. Stadt/Küste, Gebirge und Erdhorizont mit Wolken jeweils in der gewünschten
   **vollen** Auflösung rendern. Kamera, Zeit und Texturen für jeden Vergleich
   unverändert lassen.
2. Original-PNG und KI-PNG desselben fertigen Renders speichern. Gleiche Maße
   und 100%-Ausschnitte vergleichen: Küsten, Gebäude, Wolken und Horizontsäume.
3. KI-Export wiederholen: Status zeigt `Cache`. Nach Neustart des Servers erneut
   exportieren; derselbe Bildinhalt sollte auch dann aus dem Dateicache kommen.
4. Belichtung oder Bildinhalt ändern und neu rendern: neues Ergebnis statt altem
   Cachetreffer. Für ein Update der Gewichte müssen die Cachedateien nicht manuell
   gelöscht werden.

Die automatisierten Tests prüfen HTTP-Verhalten, unveränderte Eingabeabmessungen,
Ausgabeabmessungen, Cache-Invalidierung, parallele Aufträge und Fehlerfälle mit
einem simulierten Upscaler. Sie ersetzen keinen GPU- oder Bildqualitätstest:

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
node --test tests/postprocess.test.mjs
```

## Lokale 8K-Texturen herunterladen (optional)
```bash
cd ~/dev/earth-renderer
./download_8k_textures.sh
```
Das Skript lädt die kostenlosen 8K-Texturen (Erde Tag, Nacht, Wolken, Mond; CC BY 4.0 von Solar System Scope) nach `./textures/` und aktiviert sie automatisch.

## Steuerung
- **Ziehen**: Kamera um die Erde drehen
- **Scrollen**: Zoom (vom ISS-Orbit bis zur Vollansicht)
- **Shift + Ziehen**: Sonnenposition drehen
- **R**: Raytrace-Render starten
- **Esc**: Zurück zur Live-Vorschau

