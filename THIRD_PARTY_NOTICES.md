# Third-party notices

## Text direction model

`pdfmrc/text_direction.onnx` is the `ch_ppocr_mobile_v2.0_cls` text direction classifier from
[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), converted to ONNX by the
[RapidOCR](https://github.com/RapidAI/RapidOCR) project and taken unchanged from the
`rapidocr-onnxruntime` 1.2.3 package.

Copyright (c) PaddlePaddle Authors. Licensed under the Apache License, Version 2.0;
the full text is in [licenses/Apache-2.0.txt](licenses/Apache-2.0.txt).

## Text recognition model dictionary

`pdfmrc/ocr_eslav_dict.txt` is the character list of the PaddleOCR `eslav_PP-OCRv5_rec_mobile` recognition model,
taken unchanged from the RapidOCR model repository. The model itself is not bundled: pdfmrc downloads it on request.
Copyright (c) PaddlePaddle Authors. Licensed under the Apache License, Version 2.0.

## Python packages

The Windows executables bundle these packages, each under its own license:
PyMuPDF (AGPL-3.0 or commercial), pikepdf (MPL-2.0), OpenCV (Apache-2.0), NumPy (BSD-3-Clause),
Pillow (MIT-CMU), scikit-image (BSD-3-Clause), tqdm (MIT/MPL-2.0), PyWinRT (MIT), truststore (MIT), Python (PSF).

The full build adds RapidOCR (Apache-2.0) with the PaddleOCR `PP-OCRv6_det_small` text detection model
(Apache-2.0), ONNX Runtime (MIT), Shapely (BSD-3-Clause) with the GEOS library (LGPL-2.1, the separate DLLs in
`_internal/shapely.libs`, which you may replace with your own build), pyclipper (MIT), OmegaConf (BSD-3-Clause),
ANTLR 4 runtime (BSD-3-Clause), PyYAML (MIT), colorlog (MIT), requests (Apache-2.0), six (MIT),
FlatBuffers (Apache-2.0) and protobuf (BSD-3-Clause).
