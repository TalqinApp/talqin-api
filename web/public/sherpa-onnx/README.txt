sherpa-onnx WebAssembly runtime (k2-fsa/sherpa-onnx v1.13.7, streaming speech recognition, single thread, SIMD),
used by the page to run the small streaming model on the reciter's device (web/src/tracker/worker.ts).

- sherpa-onnx-asr.js: sherpa-onnx's JavaScript API
- sherpa-onnx-wasm-main-asr.js / .wasm: the runtime (sherpa-onnx with ONNX Runtime, built with Emscripten)
- sherpa-onnx-wasm-main-asr.data: a 1-byte placeholder; the release's built-in model is not used, the page
  downloads the Talqin streaming model from the server instead

sherpa-onnx is under the Apache License 2.0 (LICENSE in this folder): https://github.com/k2-fsa/sherpa-onnx
ONNX Runtime, inside the runtime, is under the MIT License: https://github.com/microsoft/onnxruntime
