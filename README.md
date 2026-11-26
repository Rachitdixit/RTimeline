# RTimeline

Created by **rachit.blend**. Use **Report a Problem** in the RTimeline sidebar or add-on preferences to open [GitHub Issues](https://github.com/Rachitdixit/RTimeline/issues/new).

RTimeline, formerly Audio Timeline Intelligence (ATI), supports Blender 4.5 LTS through 5.3 on Windows x64. Go to **Edit → Preferences → Get Extensions**, open the top-right menu, and select **Install from Disk**. Choose the extension ZIP. In the 3D Viewport, press **N** and open **RTimeline**.

The sidebar follows **Audio & Script → Analysis → Review & Corrections → Timeline Markers**. Expand **Range & Source Settings**, **Settings & Diagnostics**, **Marker Settings**, or **Manage Existing Markers** for optional controls.

## Windows setup bundle

Download the Windows setup ZIP from GitHub Releases, extract it completely, and double-click **Install-RTimeline.bat**. Save your work and close Blender when prompted. Setup chooses the newest installed Blender 4.5 through 5.3, backs up existing preferences and RTimeline files, installs and enables RTimeline, and prepares the bundled audio runtime and verified speech model offline. If Blender is not found, choose blender.exe in the file picker.

When setup finishes, open Blender and choose **RTimeline** in the 3D View sidebar. Setup logs and backups are stored in `%LOCALAPPDATA%\ATI\installer`. The bundle includes audio wheels for Blender Python 3.11 and 3.13 on Windows x64.

## Set up audio

Click **Set Up / Repair Audio** and confirm the download. ATI uses Blender's Python executable to create a separate environment under `%LOCALAPPDATA%\ATI`, then installs the pinned decoder and analysis packages. It downloads and verifies a 95 MB English speech model. The development environment occupied approximately 207 MB before model files. Blender versions with the same Python version share the runtime and all versions can share the model.

Choose a different model location in RTimeline's add-on preferences. For offline setup, extract the offline bundle, set **Model folder** and **Offline wheel folder** to its `models` and `wheels` directories, and run the same setup. Leave **Python executable** empty to use Blender's Python. Once setup completes, the narration and script are processed on the local CPU and no network is needed for analysis.

## Review a production document and narration

1. Export the production Google Doc as DOCX. Use a **Story**, **Narration**, **Script**, or **Text** heading for the complete spoken script and **Storyboard** for passages followed by bracketed visual descriptions. **Title** and **References** identify end matter. Use **Import Production DOCX** for exports that place an unlabeled script between **Voice:** and **HTML Storyboard:**. For a plain DOCX containing only spoken text, use **Import Narration-Only DOCX**. An optional **Beat: title** label before a passage supplies explicit beat information.
2. Select the narration in **Project**, or select a sound strip on the main Video Sequencer timeline and click **Use Selected Sequencer Audio** in the Sequencer's **RTimeline** sidebar. ATI analyzes the strip's source file and places markers within its visible timeline range. Retimed and nested strips require a separate audio render. Click **Import Production DOCX**. **Open Parsed Document** displays the story, pairs, and warnings in a separate Blender Text Editor window. Your current editor remains available. Use **Correct Storyboard Pair** to confirm or edit an extracted pair. The parsed text and corrections are embedded in the Blender project. ATI leaves the source DOCX intact.
3. Click **Check Script** to find all unsupported words in one report, or click **Analyze Narration** to run the check automatically before audio processing. The report lists each unsupported word and its narration line numbers. Analysis can be cancelled. Choose WAV, MP3, FLAC, or M4A narration. ATI reads whole numbers in standard English and keeps the original digits in captions. It reads `911` as “nine one one.” Spell out numbers that use a different pronunciation, such as years or phone numbers. The aligner skips URLs and asset references such as `id1576588253` while keeping them in the parsed document. A clean narration track gives the most reliable timings. Background music, room tone, and breaths can reduce pause accuracy.
4. Click **Create Timing Review** and open **ATI Timing Review** in a Text Editor. Use the entry's position and group under **Timing Review**, then click **Correct Selected Entry**. Adjust times in seconds, or link a scene or beat to sentence IDs from the review. Corrections are saved separately from the measured timing and can be reset.
5. Choose marker categories and click **Preview Markers**. Open **ATI Marker Preview** in the Text Editor to see planned names, frames, and actions. Click **Generate Markers** and confirm. Uncertain timings are excluded unless enabled. Adjust the offsets, minimum pause, and naming in the sidebar. Blender's point markers use a shared theme color. ATI stores category colors in marker metadata.
6. Select generated timeline markers and use **Lock Selected** to preserve them through regeneration. Changed markers are also preserved. Keep the `<blend name>.ati` folder beside the saved Blender file and retain access to the original audio and DOCX. If files move, relink them in **Project**.

## Match a trimmed recording to the full script

For a separately exported audio clip, keep the full script loaded and click **Analyze Narration**. RTimeline automatically checks for a trimmed recording and aligns a confidently matched passage to the clip. **Create Timing Review** shows the full-script word range. Script markers are limited to the matched passage. Scene and beat markers are available for entries fully covered by the clip.

Short, unclear, or repeated passages may need a longer clip or a smaller script excerpt. If you only trimmed a Sequencer strip and still have its full source audio, you can use the regular analysis and let ATI limit markers to the visible strip.

## Analysis modes and cache

**Artist** is the default. It runs the analysis worker below normal Windows priority and uses up to two speech-model threads. **Faster** uses normal priority and up to eight available threads. Pick a mode before starting analysis. Existing timing results can be reused in either mode.

ATI caches the most recent recording’s speech-model output locally, up to 64 MiB per worker runtime. Editing the script or pressing **Reanalyze** with the same audio can reuse that output while recomputing timings. Changing the audio or model invalidates the cache. The cache does not contain the original audio or script.

A 30-minute, 11-second repeat of the production sample was tested in Blender 5.3 with four physical CPU cores and an 8 GiB memory cap shared by Blender and the worker. Artist took 3m 06s, Faster took 2m 40s, and Artist with a script edit and cached audio took 1m 21s. All 7,584 word timings matched. Peak combined committed memory was about 2.6 GiB. The test used Windows process limits on the development PC and a light Blender scene.

## Match the scene range to the audio

Click **Detect Audio & Set Frame Range** in the RTimeline panel. ATI uses the selected or sole Sequencer sound strip and respects its trimmed range. If there is no sound strip, it uses the selected audio file duration and the current scene start frame.

## Removing markers

**Remove Generated ATI Markers** preserves adjusted, locked, and hand-placed markers. To clear the entire current scene timeline, use **Remove All Timeline Markers** and confirm. ATI clears its marker records so you can preview and generate again.

## Troubleshooting

- For setup or analysis failures, expand **Diagnostics**. Use **Set Up / Repair Audio** to reinstall dependencies or replace damaged model files.
- Reparse a changed DOCX and reanalyze changed audio. Unchanged source fingerprints and analysis settings reuse saved results. **Refresh Pauses** applies new pause thresholds while reusing the existing alignment.
- If a marker preview expires after changing a setting or moving a marker, preview again. Regenerating an eligible marker from an earlier release removes its old ATI suffix. Blender allows 63 UTF-8 bytes in a native marker name. ATI splits long narration captions at whole words and places each continuation at its aligned start time. ATI tracks clean markers by name and frame, so renamed or ambiguous matches may be skipped. Enable **Recreate missing markers** to create replacements for missing, unlocked entries. Check for renamed markers first if you want to avoid an extra marker.
- **Sentence Markers Only** places the script text at the aligned start of every script phrase, splitting at commas, sentence-ending punctuation, and gaps between aligned words. Set **Split script at pauses (s)** to control the minimum gap (default 0.20 seconds). Click Analyze Narration after upgrading to refresh the phrase timings. If you previously adjusted a sentence that now splits, review its new timings. Turn off **Include timings needing review** to skip flagged timings. Remove the previously generated markers first if switching from a different set of categories.
- If a mapping is ambiguous, use the suggested sentence IDs as a starting point and confirm the times against the narration before generating markers.

## Architecture and development

`parser.py` extracts ordered DOCX content and traceable scene and beat records using python-docx. `worker.py` manages the isolated runtime, checks the pinned model hashes, decodes audio with FFmpeg, and passes JSON between the worker and Blender. `alignment.py` runs English wav2vec2 CTC forced alignment on overlapping audio windows and reconstructs long alignments in blocks to limit memory use, reports estimated transcription differences, and detects quiet intervals independently. `timeline.py` converts timing to a marker plan using Blender's effective FPS and the configured offsets. `blender_ui.py` polls the worker and handles all Blender API calls on Blender's main thread.

The version 1 project JSON sidecar contains input fingerprints, engine and model versions, timestamped records, warnings, and manual corrections. Source paths count body blocks and table cells from one. IDs are stable when analyzing the same inputs. Inserting or deleting source entries can renumber subsequent records. Marker ownership, original names and frames, and lock state are stored per scene.

```powershell
python -m pip install -r audio_timeline_intelligence/requirements.txt
python -m pip install numpy==2.4.4
python -m audio_timeline_intelligence "C:\path\to\production.docx"
python -m unittest audio_timeline_intelligence.test_parser audio_timeline_intelligence.test_alignment -v
python audio_timeline_intelligence/build_release.py output
```

The original English speech model is [facebook/wav2vec2-base-960h](https://huggingface.co/facebook/wav2vec2-base-960h), distributed under Apache-2.0. ATI uses the quantized [ONNX Community conversion](https://huggingface.co/onnx-community/wav2vec2-base-960h-ONNX) at the revision recorded in `worker.py`. Worker wheel licensing information is included in each wheel's distribution metadata.
