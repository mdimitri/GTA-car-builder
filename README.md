# Vehicle Builder

A local web app that turns a photo of a vehicle into a low-poly game model: Hunyuan3D-2.1 makes the shape, you set
the size and draw the windows and lamps, and the app builds and exports it. One machine with an NVIDIA GPU of 8 GB or
more.

photo -> background removal -> shape job on the GPU -> size and wheels -> outlines -> low-poly build -> export

## Start

Double-click `run.bat`. It starts the server on `127.0.0.1` (this computer only), opens the browser and creates
`settings.json` on the first run. Close the window or press Ctrl+C to stop.

## Use

One workflow of six steps runs across the top of every vehicle and game model page. Each step says what it is for,
what to do now and when it is done; the highlighted button is the next thing to press.

| step | where | |
|---|---|---|
| 1 Photo and cutout | vehicle page | needed |
| 2 Shape | vehicle page | needed |
| 3 Size and wheels | game model | check it |
| 4 Mark parts | game model | optional, without parts the car is all paint |
| 5 Build and refine | game model | one build needed; refining is optional and repeatable |
| 6 Colours and export | game model | colours optional |

Steps 5 and 6 have one build button, **Build** or **Rebuild low-poly model**, with a line saying what changed since
the newest build (size or orientation, wheels, parts, painted detail, build settings, colours). Rebuild whenever it
lists something. Step 5 has three views: **Check the result**, **Fix parts on the car** (also where segmenting is) and
**Paint detail**. The loop is: check, fix parts or paint, rebuild, check again.

Hover a **?** for what
a control does. The 3D views have buttons for the 3/4, front, side, rear and top view and can show shading, shading with the triangle edges, or wireframe.
To check a mesh, **Surface** swaps its look for clay, glossy paint, zebra reflection stripes, a checker of equal
squares, direction colours, or an inside-out check (back sides red); **flat facets** shows each triangle flat.
**Light** puts a lamp beside the car that stays put while you turn it, with its direction, height and strength, and
can send it circling. The choices hold for every 3D view until the page is reloaded; painting keeps its own colours.

1. Add photos, any of:
   - drop one or several images on the page, or choose them;
   - drop or choose a folder of images;
   - type a car model in the search box. Results come from Wikimedia Commons and Openverse and are limited to CC0,
     CC BY, CC BY-SA and public domain. **Refresh: fetch more** loads further pages. Click the photos you want.
2. **Cut out** the background (rembg, largest object). **Erase / restore** fixes leftovers with a brush or polygons.
3. **Generate shape** with a seed, step count, guidance scale, mesh grid and volume decoder (**Standard** or
   **FlashVDM**, a faster decoder of the same model). About 5 minutes at 50 steps and grid 384 on an RTX 4070 laptop
   with the standard decoder. **Re-roll seed** queues another try; **Vary** also moves steps and guidance within a
   range you set. Finished meshes of a photo are scored and listed best first (see *Ranking* below).
4. While it runs, coarse previews of the shape appear in the 3D view. Afterwards look at the mesh, download the GLB,
   read the run manifest. **Job history** lists every job.
5. **Make game model** on a finished job (steps 3 to 6):
   - **Size and wheels**: type length, width, height and wheel size. The orientation and
     the photographed half are found from the camera of your photo; if the side view still shows the car wrongly,
     use **Turn the mesh** or **Detect orientation**. Proportions are kept by default (only the length is matched).
     The tyres are found by themselves (**Find wheels automatically** does it again). The two wheel circles say where
     the build puts its clean game wheels: drag them sideways, up or down, and drag the square for the radius; front
     and rear are separate. The dashed line and the red areas in 3D show what is cut off the body; its size, depth
     and whether everything below the hubs goes too are adjustable. The photographed half is mirrored to make the other one.
   - **Mark parts**: **Find parts automatically** proposes them (see *Finding parts* below), or draw windows, screens,
     lamps, indicators, plates, bumpers, skirts, grille, dark trim, wheel arch trim, window strips, door lines, handles, mirrors, wipers and exhaust on
     side, front and rear views with a metre grid. **Add** puts ready-made windows,
     lamps, indicators, plates and bumpers on the car to drag and resize, and the 3D view below shows them on it. Points snap to creases of the mesh (radius slider; hold Alt to place freely). Saved by
     itself; undo, redo and earlier versions are there.
   - **Paint detail** (in Build and refine): paint "more detail" or "less detail" on the mesh; both
     sides are painted together. **Rebuild low-poly model** stays above, so painting, rebuilding and checking repeat
     without leaving. **Surface: error heat map** under the 3D view colours the mesh by how far the newest build strays
     from the detailed one, and **Paint where the error is high** paints the worst places, to be corrected by hand.
     With **Flat underside** (on by default, in the build settings) everything under the car is pressed flat and gets
     as few triangles as possible.
   - **Build and refine**: about 3,200 triangles with four separate wheels, then checks (triangle limit, mirror
     pairs, stray glass, how well glass matches the outlines). Sliders set the budget, the simplifier, limits on the longest triangle edge and sharpest corner (off at 0), shading,
     denoising (10 % by default) and panel flattening (off by default) each also takes an exact number, and all are saved per model. **Build variation** builds
     again with slightly changed settings; every build is kept and compared in a table. An error heat map shows the
     distance to the prepared mesh in mm. In **Colours and export**, **Take colours from the photo** suggests paint, roof and trim colour. **Export** writes `<name>/<name>.glb`, a preview, a
     provenance file, `index.json` and `CREDITS.md` into the export folder (default `data/exports`). The app refuses
     to write anywhere inside `D:\GTA`.

Source page, author and licence are recorded for every searched photo. Your own photos show "Licence unknown" until
you fill the record in. Licence data comes from the search services; check the source page when it matters.

## The game's car format

Builds are made for [Skopje-242](https://github.com/mdimitri/Skopje-242): nodes `body`, `wheel_fl`, `wheel_fr`,
`wheel_rl`, `wheel_rr`; materials `paint`, `glass`, `trim`, `headlight`, `taillight`, `indicator`; plain triangle lists;
vertex colours with its daylight baked in, paint holding only the shade; x forward, y up, z right, in metres.

- A **lamp** in the front view becomes the headlights, in the rear view the tail lights; an **indicator** (or a lamp in
  the side view) is amber and is where the game blinks.
- A **number plate** drawn 0.28 to 0.62 m wide and 5 to 20 cm high, at the front or rear, is where the game puts its
  own plate. The build warns when it finds no plate or lamps.
- The 3D view draws a build **as in the game**: its car shading, the sun and night by the hour, car colours, plates,
  lamp glows and blinkers. Not drawn: its optional surface textures, wear, dents and service liveries, so it is close
  rather than pixel for pixel. The code is a copy in `app/static/gamelook.js` and `app/lowpoly/game.py`; if the game's
  car drawing changes, they have to follow.
- To use a model, copy `<name>.glb` to the game's `assets/cars/` and add `"Vehicle name": {"key": "<name>"}` to
  `assets/cars/index.json`. The app does not do this.
- Builds made before this format cannot be read by the game and are not exported; build again.

## Finding parts

**Find parts automatically** reads the mesh and, when the camera fit is good (IoU 0.85 or higher, or set by hand), the
photo laid flat onto the side, front and rear. Every proposal says where it comes from:

- **photo**: seen in the photo (dashed);
- **shape**: follows from the form of the mesh, such as glass areas or a mirror standing out (dashed);
- **typical**: nothing was seen, it is where cars usually have it (dotted). Wipers and the exhaust always are.

Body trim is told apart: rubbing strips along the doors (**Dark trim**), **Wheel arch trim** and the **Window strip**
under the side windows. Arch trim and window strip are only proposed when the photo clearly shows them, and not on dark
cars; draw them with **Add** otherwise.

Check them all. Mirrors, windows and screens are usually close; lamps, rear plates and small parts often need moving.
A photo taken from the front corner shows nothing of the rear. Moving, reshaping or pressing **Looks right** makes a
proposal yours; finding parts again never changes your own shapes. **Remove the guesses** drops the dotted ones.
The positions "cars usually have" are averages measured on the game's own car layouts.

Handles, mirrors, wipers and the exhaust are built as small clean shapes (they cost part of the triangle budget).
Mirrors are off unless **Add door mirrors** is ticked under *Build settings*.
Every part of a build is tagged in the file for the game to use if it wants to; see
[docs/CAR_PARTS.md](docs/CAR_PARTS.md). The 3D surface **part colours** shows the tags.

After a build, **Fix parts on the car** (in Build and refine) shows the parts on the low-poly car:
click one, drag its points or all of it, double-click an edge for a new point, Delete removes, Ctrl+Z undoes. Points
snap to corners of the mesh (Alt places freely). The pink squares stretch a part; the triangles inside an outline are
the ones the rebuild gives it. The chosen part's triangles of the current build are edged in pink; while you change it,
newly taken ones turn green and given-up ones red (counted by their middle; the rebuild cuts exactly along the
outline). **Rebuild low-poly model** cuts them into the model. What should be where is looked
for on the detailed mesh and the photo, which show much more than the low-poly one.

**Parts of several elements.** A headlight or tail lamp made of several pieces can be several elements acting as one:
**Add element to this part** (a second lens, an indicator, a dark insert) or **Join with another**. They move and
stretch together, and inside a part the later element covers the earlier one (**On top** changes the order).

### Segmenting the low-poly car (optional)

With `.\setup.ps1 -Parts` installed, **Segment this car and find parts** also runs Tencent's P3-SAM (from
Hunyuan3D-Part) on the newest build. It cuts the triangles into unnamed pieces; wherever pieces agree with a part the
finder proposes, that part takes their outline (source **matched to the segmented triangles**), and a lamp made of
separate pieces becomes several elements. Everywhere else the finder's outline stays. The network goes by shape alone,
so flat things such as plates and lamps without a rim of their own may well not be matched.

**Segmentation settings** (with tooltips) tune how much is caught: the least certainty a proposal needs, how strictly
pieces must agree, growing or shrinking the taken outlines, how large and how many pieces may be used, and how closely
the outline follows them. They are remembered in the browser and used the next time parts are found.

It needs the graphics card: it waits for an empty job queue and the shape model is set aside and loaded again
afterwards. The pieces of a build are kept, so finding parts again on the same build is quick.

## Status bar

The bar at the bottom shows whether the shape model is loaded and a progress bar for everything running (model
loading, shape job, mesh preparation, build, camera fit). Click it for the latest 50 log lines.

## Ranking

For each mesh the app searches the camera of the photo (yaw, pitch, roll, distance, focal length, position) that makes
the mesh silhouette overlap the cutout best, on the CPU. Score = 100 x overlap (IoU) - 0.5 x mirror residual (mm) -
0.15 x wheel residual (mm), at the profile's real size. The overlay picture shows the fitted silhouette on the photo.
It is a guide, not a judgement of quality: look at the meshes. A fit below IoU 0.93 is followed by a much wider
search; below 0.9 the page warns, and the camera is fitted again when it is next needed.
Poor fits stored by an earlier version are redone when the app starts.

**Align by hand** (beside a mesh's score) shows the mesh under the see-through cutout: drag to turn and tilt, set
roll, field of view, size and position, watch the IoU, let **Refine from here** polish it, and save. A camera saved
by hand is never replaced by itself. Loose slivers that a shape
decoder leaves around the car (FlashVDM writes very many) are removed from new meshes and ignored in older ones.

## Deleting

- **Delete** on a mesh or job removes it with its game model and builds. **Clear failed and cancelled** and **Delete
  all meshes** do the same for several at once. Queued and running jobs must be cancelled first.
- A game model can be deleted on its own page (the mesh stays), and builds one by one or all together.
- A cutout can be deleted; a photo can be deleted, or only hidden if you want to keep the meshes made from it.
  **Delete vehicle** removes everything of that vehicle.
- Deleting asks first and cannot be undone. A stored file goes only when nothing else uses it. A cutout that a mesh
  was made from is hidden, not erased. Exported models and logs are never touched.

## How jobs behave

- The shape model is loaded when the app starts, in a separate worker process that stays between jobs (it holds the
  model in main memory and gives the GPU memory back after each job). One GPU job at a time. Running out of memory or
  a driver crash ends the worker, not the app; a fresh worker loads the model again.
- The queue survives a restart. A crashed or interrupted job runs again with the same settings (three attempts at
  most). Out of memory and other errors are not retried by themselves, and no setting is ever lowered to make a job fit.
- Each finished job has a `manifest.json`: input hashes and licence record, parameters, model revision and weight
  hash, package versions, GPU and driver, duration, peak VRAM and output hash.
- The same inputs and settings are not promised to give the same mesh on another GPU or with other libraries.

## Settings

The Settings page edits `settings.json`: port, data folder, steps, grid, seed, guidance, volume decoder, variation
ranges, background removal model, VRAM cap,
job time limit, live previews, export folder, the game model profile (default sizes, triangle target and limit, wheel
sides, paint), image sources on or off, an optional Openverse token and an optional contact line. Image sites are
sent a generic User-Agent; the contact line is added to it only if you fill it in. Port and data folder apply after a
restart; moving the data folder does not move existing files.

## Logs

Always on, in `logs/`: `app.log` (rotating, 10 x 5 MB) has every request, versions, settings at start, browser errors
and full tracebacks; `worker.log` has the model worker's output between jobs; `logs/jobs/job-<n>.log` and `model-<n>.log` have the commands, parameters, input hashes, stage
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
| `repo-part/`, `models-part/` | optional part segmentation: Tencent's code, P3-SAM and Sonata weights | no, `setup.ps1 -Parts` |

Back up `data/` to keep your work.

## Install

Needs git, [uv](https://docs.astral.sh/uv/) and an NVIDIA GPU with 8 GB or more.

```powershell
.\setup.ps1
```

For the optional segmentation of the low-poly car, also run the line below (about 0.9 GB of weights; read the licence
note further down first). It has run on an 8 GB card, using up to 6 GB of it for about two minutes per new build.

```powershell
.\setup.ps1 -Parts
```

Before using pip by hand, dot-source `env.ps1` so caches stay in this folder.

## Tests

```powershell
venv\Scripts\python.exe -m unittest discover -s tests -t .
```

`venv\Scripts\python.exe -m app --fake-engine` runs the app with a stand-in engine that makes boxes, without the GPU.

## Limits

One photo per vehicle (no multi-view). The shape model guesses the sides it cannot see, and the mirrored half is a copy,
so anything one-sided (a fuel flap, an exhaust) appears on both. The camera fit uses only the outline, so it can
confuse front and back on boxy shapes, and photo colours include whatever light and reflections the photo has. No textures: colour comes from the paint and the
drawn parts. The export does not install anything into the game.

## Licence note

The model's licence is in `repo/LICENSE`. It excludes some territories (the EU, the UK and South Korea) from the
licensed area. The app records model, revision and licence file hash per mesh and makes no clearance claim.

The optional part segmentation has licences of its own. Its code and P3-SAM weights are under the Tencent Hunyuan
3D-Part Community License (`repo-part/LICENSE`), which does not apply in the EU, the UK or South Korea. It also loads
Meta's Sonata weights, released under CC BY-NC 4.0: **non-commercial use only**. None of it is part of this repository.
