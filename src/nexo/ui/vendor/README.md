# Bundled browser terminal

`xterm.js` and `xterm.css` are the upstream `@xterm/xterm` 6.1.0-beta.304
distribution, obtained from the existing VS Code installation's package cache
because this environment cannot access npm. `xterm-package.json` records its
metadata and `xterm-LICENSE.txt` retains the upstream MIT license.

Upstream: https://github.com/xtermjs/xterm.js

Serve these files locally; terminal sessions do not depend on a public CDN.
