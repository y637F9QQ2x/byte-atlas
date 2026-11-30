# PngSuite test images

The `.png` files in this directory are unmodified copies of images from
PngSuite, the PNG decoder test suite by Willem van Schaik, downloaded from
<http://www.schaik.com/pngsuite/>. They are used only as test vectors for
`byte_atlas/core/png_reader.py`.

PngSuite licence (`PngSuite.LICENSE`, verbatim):

> Permission to use, copy, modify and distribute these images for any
> purpose and without fee is hereby granted.
>
> (c) Willem van Schaik, 1996, 2011

## Files

| File | Content | Expected reader result |
|---|---|---|
| basn2c08.png | 32x32 RGB, 8-bit | decoded |
| f00n2c08.png ... f04n2c08.png | 32x32 RGB, 8-bit, filter type 0 ... 4 on every row | decoded |
| z00n2c08.png, z03n2c08.png, z06n2c08.png, z09n2c08.png | 32x32 RGB, 8-bit, zlib level 0 / 3 / 6 / 9 | decoded |
| tbrn2c08.png | 32x32 RGB, 8-bit, tRNS (white) | decoded, transparent colour (255, 255, 255) |
| basi2c08.png | RGB, 8-bit, Adam7 interlaced | unsupported |
| basn0g08.png | greyscale, 8-bit | unsupported |
| basn6a08.png | RGBA, 8-bit | unsupported |
| oi1n2c16.png | RGB, 16-bit | unsupported |
| xs1n0g01.png, xs2n0g01.png, xs4n0g01.png, xs7n0g01.png | signature byte 1 / 2 / 4 / 7 changed | rejected (signature) |
| xcrn0g04.png, xlfn0g04.png | signature CR / LF bytes changed | rejected (signature) |
| xhdn0g08.png | IHDR CRC wrong | rejected (CRC) |
| xcsn0g01.png | IDAT CRC wrong | rejected (CRC) |
| xc1n0g08.png, xc9n2c08.png | colour type 1 / 9 | rejected (colour type) |
| xd0n2c08.png, xd3n2c08.png, xd9n2c08.png | bit depth 0 / 3 / 99 | rejected (bit depth) |
| xdtn0g01.png | no IDAT chunk | rejected (IDAT) |

`tests/test_core_png_reader.py` checks the SHA-256 of every file and, for
the decodable images, the SHA-256 of the RGB data as decoded by Pillow 12.2.0.
