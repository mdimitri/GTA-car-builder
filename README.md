# Vehicle Builder

A local web app that turns a photo of a vehicle into a low-poly game model: Hunyuan3D-2.1 makes the shape, you set
the size and draw the windows and lamps, and the app builds and exports it. One machine with an NVIDIA GPU of 8 GB or
more.

photo -> background removal -> shape job on the GPU -> size and wheels -> outlines -> low-poly build -> export

## Start

Double-click `run.bat`. It starts the server on `127.0.0.1` (this computer only), opens the browser and creates
`settings.json` on the first run. Close the window or press Ctrl+C to stop.

## Use

1. Add photos, any of:
   - drop one or several images on the page, or choose them;
   - drop or choose a folder of images;
   - type a car model in the search box. Results come from Wikimedia Commons and Openverse and are limited to CC0,
     CC BY, CC BY-SA and public domain. **Refresh: fetch more** loads further pages. Click the photos you want.
2. **Cut out** the background (rembg, largest object). **Erase / restore** fixes leftovers with a brush or polygons.
3. **Generate shape** with a seed, step count and mesh grid. About 5 minutes at 50 steps and grid 384 on an
   RTX 4070 laptop. **Re-roll seed** queues another try.
4. While it runs, coarse previews of the shape appear in the 3D view. Afterwards look at the mesh, download the GLB,
   read the run manifest. **Job history** lists every job.
5. **Make game model** on a finished job:
   - **Size and wheels**: type length, width, height and wheel size. Swap front and back or the kept half if needed;
     drag the wheel circles onto the wheels. The photographed half is mirrored to make the other one.
   - **Outlines**: draw windows, screens, lamps, plates, bumpers, dark trim and door lines on side, front and rear
     views with a metre grid. Saved by itself; undo, redo and earlier versions are there.
   - **Build and export**: about 3,200 triangles with four separate wheels, then checks (triangle limit, mirror
     pairs, stray glass, how well glass matches the outlines). **Export** writes `<name>/<name>.glb`, a preview, a
     provenance file, `index.json` and `CREDITS.md` into the export folder (default `data/exports`). The app refuses
     to write anywhere inside `D:\GTA`.

The exported GLB has nodes `body`, `wheel_fl`, `wheel_fr`, `wheel_rl`, `wheel_rr`, materials `paint`, `glass`, `trim`,
and uses x forward, y up, z right, in metres.

Source page, author and licence are recorded for every searched photo. Your own photos show "Licence unknown" until
you fill the record in. Licence data comes from the search services; check the source page when it matters.

## How jobs behave

- One GPU job at a time, each in its own process, so running out of memory or a driver crash does not stop the app.
- The queue survives a restart. A crashed or interrupted job runs again with the same settings (three attempts at
  most). Out of memory and other errors are not retried by themselves, and no setting is ever lowered to make a job fit.
- Each finished job has a `manifest.json`: input hashes and licence record, parameters, model revision and weight
  hash, package versions, GPU and driver, duration, peak VRAM and output hash.
- The same inputs and settings are not promised to give the same mesh on another GPU or with other libraries.

## Settings

The Settings page edits `settings.json`: port, data folder, steps, grid, seed, background removal model, VRAM cap,
job time limit, live previews, export folder, the game model profile (default sizes, triangle target and limit, wheel
sides, paint), image sources on or off, an optional Openverse token and an optional contact line. Image sites are
sent a generic User-Agent; the contact line is added to it only if you fill it in. Port and data folder apply after a
restart; moving the data folder does not move existing files.

## Logs

Always on, in `logs/`: `app.log` (rotating, 10 x 5 MB) has every request, versions, settings at start, browser errors
and full tracebacks; `logs/jobs/job-<n>.log` and `model-<n>.log` have the commands, parameters, input hashes, stage
times, GPU memory samples and all output of one shape job or game model; `crash.log` catches native crashes. The
**Logs** page shows, filters and zips them. The Openverse token and your contact line are blanked; they do contain
folder paths, file names and search words, so read a zip before sharing it.

## Files

| path | what it is | in git |
|---|---|---|
| `app/` | server, GPU worker and front end (plain JavaScript, no build step) | yes |
| `app/static/vendor/three/` | three.js 0.170.0 for the viewer (MIT) | yes |
| `tests/` | tests that need no GPU, model or network | yes |
| `data/` | database, photos, cutouts, meshes, models, exports and manifests | no |
| `logs/` | see Logs above | no |
| `settings.json` | your settings, including any token | no |
| `venv/`, `python/` | Python 3.10 environment | no, `setup.ps1` |
| `repo/` | Tencent's Hunyuan3D-2.1 code | no, `setup.ps1` |
| `hf_cache/` | shape model weights, 7.4 GB, revision `0b94677654c57bb9a6b6845cd7b704ccf551d327` | no, `setup.ps1` |
| `cache/u2net/` | background removal models | no, downloaded on first use |

Back up `data/` to keep your work.

## Install

Needs git, [uv](https://docs.astral.sh/uv/) and an NVIDIA GPU with 8 GB or more.

```powershell
.\setup.ps1
```

Before using pip by hand, dot-source `env.ps1` so caches stay in this folder.

## Tests

```powershell
venv\Scripts\python.exe -m unittest discover -s tests -t .
```

`venv\Scripts\python.exe -m app --fake-engine` runs the app with a stand-in engine that makes boxes, without the GPU.

## Limits

One photo per vehicle (no multi-view). The shape model guesses the sides it cannot see, and the mirrored half is a copy,
so anything one-sided (a fuel flap, an exhaust) appears on both. No textures: colour comes from the paint and the
drawn parts. The export does not install anything into a game.

## Licence note

The model's licence is in `repo/LICENSE`. It excludes some territories (the EU, the UK and South Korea) from the
licensed area. The app records model, revision and licence file hash per mesh and makes no clearance claim.
