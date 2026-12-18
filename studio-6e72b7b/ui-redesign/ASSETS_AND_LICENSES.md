# Asset and dependency inventory

| Component | Source and rights | Use |
| --- | --- | --- |
| Star Office UI layout and license | MIT code at pinned commit `f29c107e9728a72f2635f10b4e8203b29b37221d`. The original license and separate artwork notice accompany the copied layout. | Reuses scene dimensions and the central layout anchor. |
| Laboratory interiors, furniture and avatars | Original Canvas geometry in `office.js`. | Eleven functional areas, eight hand-drawn pixel sprites and status-driven movement. |
| Interface glyphs, UI and charts | Text glyphs, CSS, JS and Canvas authored for this frontend. Uses installed system fonts. | All runtime resources local. |
| Pixel Agents | Reviewed as a technical reference. The existing editor integration would require replacing its event source and separately reviewing artwork terms. | Evaluation only. |
| Phaser | MIT Canvas/WebGL engine evaluated for rendering. The existing floor uses browser Canvas directly. | Evaluation only. |

The renderer uses no upstream Star Office art, guest character art, CDN, analytics or remote integration. The Star Office code and artwork terms are distinct.

| Copied file | SHA-256 |
| --- | --- |
| `vendor/star-office/layout.js` | `5f70b690a4f3a89948693e7b4f5c0457e691c508e4907e990edba14dbdb287de` |
| `vendor/star-office/LICENSE` | `7607d66fc2057f703576926e53534758575a59abb5bad5d2be27a2dceaf2f8d4` |

[Star Office UI at the pinned revision](https://github.com/ringhyacinth/Star-Office-UI/tree/f29c107e9728a72f2635f10b4e8203b29b37221d) · [Star Office license and art notice](https://github.com/ringhyacinth/Star-Office-UI/blob/f29c107e9728a72f2635f10b4e8203b29b37221d/LICENSE) · [Pixel Agents](https://github.com/pixel-agents-hq/pixel-agents) · [Phaser](https://github.com/phaserjs/phaser)
