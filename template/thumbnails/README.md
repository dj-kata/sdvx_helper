# OBS template sample previews

These PNGs are static sample renders of the HTML templates, not live screenshots
or player data. The matching PNG name is the HTML file's stem. The catalog does
not need OBS or a network connection to display a preview.

To refresh previews after changing a template, use Node.js with Playwright
installed in a separate workspace and run:

```sh
NODE_PATH=/path/to/playwright-workspace/node_modules node misc/generate_obs_previews.cjs
```

Playwright's Chromium can be installed with `npx playwright install chromium`
from that workspace. To use system Chromium instead, set
`CHROMIUM_EXECUTABLE` to its path.
