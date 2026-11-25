# Bundled Three.js runtime

Pinned upstream package: `three@0.186.1` from https://registry.npmjs.org/three/0.186.1.
Upstream project: https://github.com/mrdoob/three.js. MIT license retained in THREE-LICENSE.txt.
Built with `esbuild@0.28.2`; no runtime CDN or package installation is required.

Entry:

```js
import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
window.THREE = Object.assign({}, THREE, { GLTFLoader });
```

Build: `esbuild entry.js --bundle --format=iife --platform=browser --target=es2020 --minify --legal-comments=inline --outfile=studio-three.js`

SHA-256: `2b54aaeb5e7bb8b9c62b1b98b82ea621d08fb12e754ea08bc83c5801652aecc6`.

Generated source may use global THREE and THREE.GLTFLoader. The server inlines this bundle when needed and embeds approved revision assets as data URLs; arbitrary external network access remains blocked. GLB inputs must be self-contained and not require external sidecar files or remote decoder services.

# Bundled Prism highlighter

Pinned upstream package: `prismjs@1.30.0` from https://registry.npmjs.org/prismjs/1.30.0 (tarball integrity checked).
Upstream project: https://github.com/PrismJS/prism. MIT license retained in PRISM-LICENSE.txt.
`prism.js` sets `window.Prism = { manual: true }`, then joins `components/prism-{core,markup,css,clike,javascript}.min.js` in that order. The workbench uses it only to color the Source view.

SHA-256: `9d6c85e3be1cc6871e0a4f9efc764f3963954a41c7aa50cb3bb1e15ebb9ec833`.
