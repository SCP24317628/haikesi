# Local recognition attribution

The capture, window, name-matching, OCR-wrapper and augment-detector algorithms
in this directory are adapted from AramHex, Copyright (c) 2026 czgreat,
under the MIT license. See LICENSE-AramHex.txt.

Modifications for 海克斯助手·纯净版: replaced remote feature configuration with
fixed local parameters; removed multilingual third-party dictionary imports;
required explicit packaged model paths and disabled all OCR download fallbacks;
adapted RapidOCR 3.10 lazy model loading; integrated a Tencent-only dictionary.
Added an 0.80 minimum OCR confidence gate before publishing a matched name.
The recognition module contains no remote overrides or telemetry. The independent
statistics snapshot in resources/aramhex is licensed under CC BY-NC 4.0. Source comments documenting upstream history are retained.

The application must never instantiate an OCR dependency without passing the
packaged model directory. Missing models fail visibly and are not downloaded.
