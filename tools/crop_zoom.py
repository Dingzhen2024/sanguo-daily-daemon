# -*- coding: utf-8 -*-
"""Crop + upscale a PNG for inspection.

Usage: python crop_zoom.py <src> <out.png> <x,y,w,h> <scale>
"""
import sys

import cv2
import numpy as np


def main():
    src, out = sys.argv[1], sys.argv[2]
    x, y, w, h = [int(v) for v in sys.argv[3].split(",")]
    scale = float(sys.argv[4]) if len(sys.argv) > 4 else 2.0
    im = cv2.imdecode(np.fromfile(src, dtype=np.uint8), cv2.IMREAD_COLOR)
    crop = im[y:y + h, x:x + w]
    if scale != 1.0:
        crop = cv2.resize(crop, (int(w * scale), int(h * scale)),
                          interpolation=cv2.INTER_NEAREST if scale >= 2 else cv2.INTER_AREA)
    cv2.imencode(".png", crop)[1].tofile(out)
    print("ok", out, crop.shape)


if __name__ == "__main__":
    main()