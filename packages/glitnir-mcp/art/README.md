# The project's own pictures of creatures

`painted/` holds pictures of creatures for which the public domain tiles have nothing that fits,
32 by 32 pixels each. They were painted before release with an image model and reduced to tiles by
code. `painted/parts/` are small overlays for the mounts, drawn by code alone.

They aren't part of the Dungeon Crawl Stone Soup tiles, and that project's CC0 statement doesn't
cover them. They go under the package's own license, MIT (see ../LICENSE).

`scripts/build_tokens.py` puts them into `tokens.png` with the tiles. In a recipe,
`painted/NAME` is `painted/NAME.png`.
