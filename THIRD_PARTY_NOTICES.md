# Third-party notices

Work by others that this repo carries, with its author and licence. Packages installed from
the lock files carry their own licences; the fonts' licence is in `web/src/fonts/OFL.txt`.

## "80s Wedge" car model

- **Author:** drcollect, from Collect Cars
- **Source:** <https://github.com/drcollect/collect-cars> (`models/full/wedge.glb`, commit `9b8eb87431d86cc9c9b4a8c89c1d402d978e337c`)
- **Licence:** Creative Commons Attribution 4.0 International (CC BY 4.0), <https://creativecommons.org/licenses/by/4.0/>
- **Files:** the unchanged original and its notice in `assets/car/model/`; the versions the web pages load, `web/public/car/full.glb` and `light.glb`
- **What we changed:** resized to the simulator's car; wheels moved to its axles and scaled to its tyres; materials replaced with our own (repainted); parts merged by material and simplified, with fewer triangles still in `light.glb` (which has no normals); one wheel's shape used at all four corners, turned to face out on the left; the tyres and the right side window, which faced inwards, turned right side out. Thruster ports and struts are drawn on it by our code.
