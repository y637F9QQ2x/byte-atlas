# Byte Atlas

Hilbert-curve and entropy visualisation of binary data for Binary Ninja.

Byte Atlas draws the bytes of a file, of a view's mapped segments or of a
selection as a square image in which bytes that are close in the data stay
close in the picture (a Hilbert-curve layout). Pixels are coloured by local
entropy, byte class or byte value, sections and segments are outlined, and the
map links back to addresses. It also draws a 256 x 256 byte-pair map, and
finds, explains and annotates high-entropy regions (packed, compressed or
encrypted data), including file overlays that no segment maps.

## Features

- Hilbert-curve maps of the raw file, the mapped segments or a selection,
  coloured by local Shannon entropy, byte class or byte value. Section and
  segment boundaries are outlined, and the report says where every piece of
  the map comes from.
- From the map to an address: the report cuts the map into tiles that show
  their source range when you hover over them and go to their first address
  when clicked; **Go to Pixel...** jumps to the address of one exact pixel.
  From an address to the map: **Locate Current Address** draws a crosshair on
  the pixel holding the cursor address.
- Sources of any size: data is read in pieces, and maps of sources larger than
  `byteatlas.maxBytes` are built from evenly spaced samples, so the whole file
  is always shown.
- Entropy colours and region thresholds are corrected for the small-sample
  bias of short windows, so encrypted data is fully red and scores the same
  at any window or block size.
- A high-entropy region report with byte-exact edges next to padding, the
  section and permissions of each region, whether code overlaps it, a
  chi-square test that tells encrypted from compressed data, and an
  entropy-against-offset chart.
- Annotate comments and tags the regions as one undoable action and removes
  the annotations of earlier runs that no longer apply.
- A 256 x 256 byte-pair (digraph) map with axis labels and the most frequent
  pairs.
- Images are shown in HTML reports and can be saved as PNG files.
- The analysis code in `byte_atlas/core/` uses only the Python standard library.

## Usage

The commands are in the **Plugins > Byte Atlas** menu and the command palette.
The whole-view commands read the bytes selected by `byteatlas.source` (the raw
file by default); the selection commands work on the selected range.

| Command | What it does |
|---|---|
| Byte Atlas > Hilbert Map > Entropy | Hilbert map coloured by local Shannon entropy: blue (none), green (half), red (as much as random data scores in a window of that length). |
| Byte Atlas > Hilbert Map > Byte Class | Hilbert map coloured by byte class: black 0x00, blue printable ASCII 0x20-0x7E, green ASCII control 0x01-0x1F and 0x7F, red 0x80-0xFE, white 0xFF. |
| Byte Atlas > Hilbert Map > Byte Value | Hilbert map shaded by byte value, black 0x00 to white 0xFF. |
| Byte Atlas > Hilbert Map > Locate Current Address | Right-click (or palette) command at the cursor: draws a Hilbert map, in the mode used last, with a yellow crosshair on the pixel holding the current address. |
| Byte Atlas > Hilbert Map > Go to Pixel... | Asks for a pixel `x, y` of the last Hilbert map of this view and navigates to the first address it shows. |
| Byte Atlas > Byte-Pair Map | 256 x 256 image: row = a byte, column = the byte that follows it, brightness = how often that pair occurs. |
| Byte Atlas > High-Entropy Regions > Show Report | Markdown report of the runs of high-entropy blocks, with links, sections, permissions, a chi-square hint and an entropy profile. |
| Byte Atlas > High-Entropy Regions > Annotate | Adds one comment line and a "High Entropy" tag at the start of every mapped region, as one undoable action, and removes those of earlier runs that are no longer regions. Existing comment text is kept. |
| Byte Atlas > High-Entropy Regions > Clear Annotations | Removes the lines and tags added by Annotate and leaves all other comment text and tags alone. |
| Byte Atlas > Selection > Hilbert Map (Entropy) | Entropy Hilbert map of the selected bytes. |
| Byte Atlas > Selection > Hilbert Map (Byte Class) | Byte-class Hilbert map of the selected bytes. |
| Byte Atlas > Selection > Hilbert Map (Byte Value) | Byte-value Hilbert map of the selected bytes. |
| Byte Atlas > Selection > Byte-Pair Map | Byte-pair map of the selected bytes. |
| Byte Atlas > Save Last Image As... | Saves the last image rendered for this view as a PNG file. |

The map and region commands run as background tasks that report one rising
percentage in the status bar and can be cancelled. Results that are not a
report (Annotate and Clear summaries, nothing to render, errors) are shown in
a message box and written to the log.

### Reading a Hilbert map

Each pixel covers N bytes (the report says how many): pixel number i along the
curve shows source offsets [i x N, (i + 1) x N). The curve starts in the
top-left corner and ends in the top-right corner. To find out what a part of
the map shows:

- hover over it: the map is made of up to 16 x 16 tiles, and each tile's
  tooltip gives its pixel and source ranges and the sections it holds;
- click it: the tile links to the first address it shows;
- read coordinates off the edges: the x (top) and y (left) pixel coordinates
  of the tile corners are written along the map;
- for one exact pixel use **Go to Pixel...** (x runs left to right, y top to
  bottom, both from 0). Within a tile, count from the labelled corner, or
  save the image (**Save Last Image As...**) and point at the pixel in an
  image viewer that shows the cursor position;
- the "Where the bytes come from" table lists every section, segment and
  unmapped part with its source offsets, its addresses (a link) and its first
  and last pixel, and those boundaries are outlined in the map (pixels along
  the edge are lightened or darkened; turn this off with
  `byteatlas.drawBoundaries`).

With the raw file as the source, source offsets are file offsets; parts of the
file that no segment maps (headers, overlays, appended data) are listed as
"not mapped". With the mapped segments, the segments are joined end to end, so
the address gaps between them take no space in the image; the table gives
each piece's address range. Zero-fill memory with no file bytes behind it
(`.bss`) is left out unless `byteatlas.includeUnbacked` is on, in which case it
is drawn in dark purple.

Pixels without data are transparent in the report (they show the report
background) and magenta (255, 0, 255) in a saved PNG viewed without
transparency.

## Settings

All settings are in the **Byte Atlas** group. They are read when a command
starts, with the current view passed as the settings resource.

| Setting | Default | Meaning |
|---|---|---|
| `byteatlas.hilbertOrder` | 9 | The image is 2^order pixels wide and high (1 to 10; 9 gives 512 x 512). |
| `byteatlas.entropyWindow` | 256 | Bytes around each pixel used for its entropy (16 to 65536). |
| `byteatlas.source` | `file` | `file`: the raw file contents, including headers and overlays. `view`: the mapped segments, joined in address order. Used by the whole-view maps and the region commands. |
| `byteatlas.maxBytes` | 67108864 (64 MiB) | Maps of larger sources are computed from evenly spaced samples covering the whole source, reading about this many bytes (4096 to 4294967296). Entropy samples are never shorter than 256 bytes (or the entropy window, if shorter), so entropy maps may read more (see below). Region scans always read every byte. |
| `byteatlas.includeUnbacked` | off | Also draw zero-fill memory (such as `.bss`) of the mapped segments and selections, in its own colour. |
| `byteatlas.drawBoundaries` | on | Outline sections, segments and unmapped parts in Hilbert maps. |
| `byteatlas.classBlend` | off | In byte-class maps with several bytes per pixel, mix the class colours by their share instead of showing the most common class. |
| `byteatlas.saveImages` | off | Ask for a file name and also save every image as a PNG file. |
| `byteatlas.regionBlockSize` | 1024 | Block length, in bytes, used by the region commands (64 to 1048576). |
| `byteatlas.regionThreshold` | 7.2 | Blocks scoring at least this much (0 to 8) form high-entropy regions; random data scores 8.0 at any block size (see below). |
| `byteatlas.regionMergeGap` | 0 | Join runs separated by at most this many low-entropy blocks into one region (0 to 64). |
| `byteatlas.regionLimit` | 1000 | The region commands list or annotate at most this many regions (1 to 100000). |
| `byteatlas.annotateTags` | on | Annotate also adds a "High Entropy" data tag at every region start, so the regions are listed in the Tags sidebar. |

Out-of-range values are clamped to these limits.

## How the images are built

- **Layout.** An image of order k is n = 2^k pixels square. Every pixel covers
  ceil(length / n^2) bytes (at least one): chunk i is drawn at position i of
  the Hilbert curve.
- **Large sources.** When the source is longer than `byteatlas.maxBytes`, each
  pixel is computed from maxBytes / pixels bytes taken from the middle of its
  chunk, so the map still covers the whole source; the report says so. In
  entropy maps a sample is never shorter than min(window, 256) bytes, because
  the entropy of a few bytes says nothing about the data (one byte always
  scores 0, four bytes nearly always score as random): such maps read up to
  256 bytes per pixel (256 MiB at order 10), more than maxBytes, and the
  report says how much was read. When that sample would hold a whole chunk,
  every byte is read and the full window is used. A window longer than 256
  bytes is shortened to the sample length when the budget is too small for
  it, and the report warns about it.
- **Entropy.** Shannon entropy of a window of w = max(window, bytes per pixel)
  bytes centred on the pixel's chunk (moved inwards at the ends of the data,
  shrunk to the whole input when the input is shorter, and at most 16 MiB,
  taken from the middle of longer chunks). Short windows of
  random data cannot hold every byte value equally often, so they measure less
  than 8 bits per byte: about 7.17 for 256 bytes and 7.81 for 1024 bytes. The
  entropy is therefore divided by the exact expected entropy of w random bytes
  (capped at 1) and coloured linearly from blue (0) to green (0.5) to red (1):
  encrypted data is fully red at any window size. The legend gives the
  corresponding bits per byte.
- **Byte class.** The most common class among the chunk's bytes; ties go to
  the lower class in the order zero, printable, control, high, 0xFF. With
  `byteatlas.classBlend` the class colours are mixed by their share.
- **Byte value.** The mean byte value of the chunk as a grey level.
- **Byte-pair map.** For every adjacent pair (a, b) the pixel in row a and
  column b is black when the pair never occurs, otherwise on a black, red,
  yellow, white ramp of log(1 + count) / log(1 + highest count). Each byte
  value is 2 x 2 pixels in the report, with labels every 0x20. Sources larger
  than `byteatlas.maxBytes` are counted in evenly spaced samples.

## High-entropy regions

The region commands scan the source chosen by `byteatlas.source`: with `file`
(the default) the whole raw file, so packed or encrypted overlays and data
appended after the last segment are found too; regions in file bytes that no
segment maps are listed by file offset and cannot be annotated. With `view`
only the mapped segments are scanned, and the report says how many file bytes
were left out. Every section, segment or unmapped part is scanned on its own,
so a region never spans two of them, and every byte is read (in pieces).

Each part is cut into blocks of `byteatlas.regionBlockSize` bytes. A block's
score is its entropy scaled so that random data scores 8.0 whatever the block
size (8 x entropy / expected entropy of random data of that length), so the
default threshold of 7.2 (90% of random) works for every block size: random
bytes measure about 7.8 bits per byte in 1024-byte blocks and only about 7.2
in 256-byte blocks, but both score 8.0. A trailing block shorter than half a
block is scored together with the block before it. Every maximal run of blocks
scoring at least `byteatlas.regionThreshold` (with up to
`byteatlas.regionMergeGap` low blocks inside) that spans at least one block
length is a region. Its outer edges are then moved from the block boundary to
the byte where the entropy changes most sharply; next to zero or 0xFF padding
the edge is exact.

The report gives, for each region, its start (a link) and end, which are
half-open ranges (the end is the first byte after the region), its length,
section or segment, permissions, whether a function overlaps it, its mean and
peak entropy in bits per byte, and the chi-square test of its byte frequencies
against a uniform distribution (as in `ent`; regions over 4 MiB are tested on
evenly spaced samples). A p-value between 0.01 and 0.99 is what encrypted or
random data gives; compressed data has slightly uneven byte frequencies and
gives a p-value below 0.01 once a few kilobytes are tested; above 0.99 the
frequencies are too even for chance (a table or a counter). Regions shorter
than 1280 bytes are too short to tell. These are hints, not proof. Below the
table, an entropy profile plots every block's entropy against its offset, with
the threshold and the boundaries, and a table maps its x axis to offsets and
addresses (each row names one byte; the right edge is the last byte).

In the tests, with the default settings, regions cover at least 90% of zlib-
(levels 1 and 9) and LZMA-compressed English-like text, while the same text
uncompressed (under 5 bits per byte) yields none.

Annotate writes one line starting with `Byte Atlas: high-entropy region` at the
start of each mapped region, for example
`Byte Atlas: high-entropy region [0x405000, 0x409e20) (end exclusive; 20,000 bytes, mean 7.81 bits/byte, peak 7.84); likely encrypted or random (uniform byte frequencies)`,
adds a "High Entropy" tag with the same text (`byteatlas.annotateTags`), and
records the addresses in the view's metadata under
`byte_atlas.annotated_addresses`. Running it again replaces those lines and
tags and removes them from addresses that are no longer region starts, so the
view always shows the latest result; a message box says how many were added,
updated and removed. Everything happens in one undoable action.

## Limitations

- Pure Python. Memory stays bounded (data is read in pieces of at most a few
  MiB), but time grows with the bytes read: on the development machine
  (Python 3.14, Windows 11), 64 MiB of random data took roughly 3-5 s for an
  entropy map at order 9, under 1 s for a byte-class or byte-value map, 5-10 s
  for a byte-pair map and about 3-4 s for a region scan; expect different
  numbers elsewhere. Region scans read every byte of the source, so a
  multi-gigabyte file takes minutes (the task can be cancelled).
- Images are at most 1024 x 1024 pixels, and the map is shown in Binary
  Ninja's HTML report view: tiles give hover text and links, but there is no
  live, zoomable canvas inside the Binary Ninja window.
- The PNG reader in `byte_atlas/core/png_reader.py` exists to check the
  output in the tests; it decodes only 8-bit RGB, non-interlaced PNG files.
- The automated tests run the commands against a stub of the Binary Ninja API
  (`tests/fake_binaryninja`) whose signatures are compared with the API
  sources of a local Binary Ninja installation when one is found. They do not
  drive a live Binary Ninja UI, so how the report view displays the embedded
  images and tooltips is not covered by them.

## Development

Run the tests from the repository root:

```
python -m pytest tests/
```

They need Python 3.10 or newer and pytest; when Pillow is installed it is used
for extra cross-checks of the PNG files. Known-answer vectors come from OEIS
A059252 and A059253 (Hilbert curve coordinates), Rosetta Code's "Entropy" task,
the standard CRC-32 check value, and PngSuite (`tests/data/pngsuite`, see its
`PROVENANCE.md`).

## License

MIT License. Copyright (c) 2026 Kazuma Matsumoto. See [LICENSE](LICENSE).
