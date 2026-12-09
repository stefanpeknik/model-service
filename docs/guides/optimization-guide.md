# Optimization Guide

This guide collects runtime optimization options for ONNX-based models in Model Service. Use it after your model is already exported to ONNX, uploaded to MLflow, and described in a model file in `catalog/models/`.

## When to Use This Guide

Use these settings when you want to improve inference latency, throughput, or GPU utilization without changing the model architecture.

Typical cases:

- TensorRT acceleration on NVIDIA GPUs.
- CUDA or CPU execution provider selection.
- Mixed precision such as `float16`.
- Batch size and queue tuning.
- External weight or model loading behavior during startup.

## TensorRT Execution Provider

TensorRT is usually the first optimization to try on NVIDIA hardware. It can reduce latency and improve throughput by building optimized inference kernels for the exported ONNX graph.

### How It Works

1. **Model Compilation**: On first run, TensorRT analyzes your ONNX graph and builds an optimized engine for your specific GPU model and batch size.
2. **Engine Caching**: The built engine is cached to disk, so subsequent restarts skip the compilation step.
3. **Inference**: TensorRT uses highly tuned kernels for inference, often 2–5x faster than generic ONNX Runtime.

### Setup in the Model File

Turn TensorRT on in the `runtime` of your model file:

```yaml
runtime: {use: onnx, tensorrt: true, fp16: true, workspace_gib: 8, optimization_level: 3, threads: 4}
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
batching: {max_size: 256, wait_s: 0.05}
```

The `onnx` runtime (`src/components/runtimes/onnx.py`) turns these into ONNX Runtime's TensorRT options:

```python
trt_options = {
  "device_id": 0,                                         # GPU device index
  "trt_fp16_enable": fp16,                                # Use float16 for faster inference
  "trt_engine_cache_enable": True,                        # Cache compiled engines to disk
  "trt_engine_cache_path": cache_dir,                     # <cacheRoot>/<id>/<first 12 hex digits of the digest>
  "trt_timing_cache_enable": True,                        # Cache kernel timing info for faster rebuilds
  "trt_max_workspace_size": workspace_gib * 1024**3,      # Workspace for kernel search
  "trt_builder_optimization_level": optimization_level,   # 1=fast build, 5=slow but highly optimized
  "trt_profile_min_shapes": f"{input}:1x{shape}",         # Minimum input shape for batching
  "trt_profile_max_shapes": f"{input}:{max_size}x{shape}",  # Maximum input shape for batching
  "trt_profile_opt_shapes": f"{input}:{max_size}x{shape}",  # Expected typical shape for optimization
}
```

The input's name is read from the graph, `shape` is `input.shape`, and `max_size` is `batching.max_size`. The profile uses `input.shape`, not the shape after `pre:`, so a `pre:` transform that changes the shape (`resize`, `center_crop`) breaks the TensorRT profile.

### Key Parameters

| Parameter | Purpose | Default | When to Adjust |
|-----------|---------|---------|-----------------|
| `tensorrt` | Try TensorRT first | false | Set to true on GPU workers |
| `fp16` | Use float16 precision | true | Set to false if the model does not tolerate it |
| `workspace_gib` | GPU memory for kernel search | 8 | Increase for high-res models to find better kernels |
| `optimization_level` | Build speed vs quality | 1 | Use 1 for fast development, 3–5 for production |
| `input.shape`, `batching.max_size` | Batch size range | required | The shape profile follows from them |

Engine caching is always on. Changing any of these, or anything else that changes the model's digest, builds a new engine in a new cache folder.

### Where to Put the Cache Path in Helm

Store the cache in a shared location that persists across pod restarts. The chart value `modelSettings.cacheRoot` (`/mnt/cache/trt_cache` by default) names it, and the worker files mount a volume there.

**Option 1: Use an emptyDir volume (data lost on pod restart)**

In your worker group file in `deploy/helm/environments/<environment>/workers/`, mount an `emptyDir` at `/mnt/cache`:

```yaml
template:
  spec:
    containers:
      - name: ray-worker
        volumeMounts:
          - name: trt-cache
            mountPath: /mnt/cache
    volumes:
      - name: trt-cache
        emptyDir: {}
```

**Option 2: Use a PersistentVolumeClaim (data persists across restarts)**

For production, use the claim the chart creates, `<release>-trt-cache` (`storage.tensorrtCacheSize`, 20 GiB by default):

```yaml
# In worker group template
volumeMounts:
  - name: trt-cache
    mountPath: /mnt/cache
volumes:
  - name: trt-cache
    persistentVolumeClaim:
      claimName: {{ .Release.Name }}-trt-cache
```

Once a TensorRT engine is built and cached, subsequent pod restarts will reuse it, avoiding the 1–5 minute compilation overhead. Nothing prunes old engines, see [Deployment Guide](deployment-guide.md#the-caches-only-grow).

### First Run Overhead

The first deployment or after cache cleanup, TensorRT will take **1–5 minutes** to compile the engine, depending on model size and `optimization_level`. Plan for this during initial tests.

### Fallback Order

The `onnx` runtime uses this provider order:

```python
providers=[
  ("TensorrtExecutionProvider", trt_options),  # only with tensorrt: true
  "CUDAExecutionProvider",
  "CPUExecutionProvider",
]
```

Notes:

- TensorRT comes first so ONNX Runtime prefers it when available.
- CUDA and CPU providers stay as fallbacks.
- If TensorRT is not available (e.g., on CPU-only nodes), ONNX Runtime automatically falls back to CUDA, then CPU. The replica logs a warning, and `GET /<model-id>/describe` lists the providers it actually uses.

## Precision and Dtype

Many models can run faster with reduced precision, especially on GPUs.

### Where Precision is Decided

Precision is determined in three places, in this order:

1. **ONNX Export** (highest priority): If you export the model as `float16` or quantized, the artifact inherits that precision.
2. **Runtime** (middle): The `onnx` runtime's `fp16: true` tells TensorRT to use float16 kernels. The `timm` runtime's `autocast: fp16` runs the forward pass under autocast.
3. **Input Data** (lowest priority): The dtype of the batch the runtime gets: the model's `input`, as the `pre:` transforms change it.

### Common Options

- **float32**: Maximum compatibility, typically required for accuracy-sensitive models.
- **float16**: ~2x speedup on Tensor Cores, acceptable for most image models, often imperceptible loss of accuracy.
- **int8**: Quantized inference, requires calibration, best 3–4x speedup, but model must be trained/exported for it.
- **Mixed precision**: Export key layers as float16, others as float32. Requires custom export logic.

### How to Use

For most models, keep float16 enabled in TensorRT:

```yaml
runtime: {use: onnx, tensorrt: true, fp16: true}
```

If the model was exported as float16 in ONNX:

```python
import onnx
model = onnx.load("model_fp16.onnx")
# model graph already uses float16 initializers and ops
```

If the graph needs float32 input, convert the uint8 tiles in `pre:`, for example with `normalize`, which gives float32:

```yaml
pre: [{use: normalize, preset: imagenet}]
```

### Testing Precision

Start with float32 to confirm the model runs correctly, then enable float16 and compare outputs:

1. Benchmark inference time with `fp16: false`.
2. Set `fp16: true` and re-benchmark.
3. Measure output differences (should be <1% for most models).
4. If differences are acceptable, keep float16 enabled.

## Batch and Queue Tuning

Batching is often the simplest throughput optimization. When many tiles arrive, the model host collects them into one batch and passes them together to the runtime.

### Where to Set It

In the model file:

```yaml
batching:
  max_size: 16
  wait_s: 0.1
```

The model host batches concurrent calls itself ([Batching](../architecture/batching.md)). `batching.max_size` is part of the model's digest and sets the TensorRT shape profile; `wait_s` is not.

### Parameters

| Parameter | Meaning | Example | Trade-off |
|-----------|---------|---------|-----------|
| `max_size` | Maximum tiles to batch together before forcing inference | 16 | Larger = higher throughput, higher latency |
| `wait_s` | How long to wait for more tiles before inferencing a smaller batch | 0.1 | Longer = better batching, higher latency |

A batch runs once it holds `max_size` tiles, or after waiting `wait_s` seconds for more.

The queue in front of each replica follows from `max_size` unless the model's `serving` block sets it: `max_ongoing_requests` defaults to 2 × `max_size` and `max_queued_requests` to 16 × `max_size` ([Configuration Reference](configuration-reference.md#3-deployment-level-tuning)). A pipeline run keeps at least its largest model's `max_size` tiles in flight, so batches can fill.

### Tuning Strategy

**For low-latency workloads:**
- `max_size: 2–4`
- `wait_s: 0.01` (10ms)
- Trade: Each inference runs on fewer samples, but requests are processed faster.

**For high-throughput workloads:**
- `max_size: 32–64`
- `wait_s: 0.2–0.5` (200–500ms)
- Trade: Larger batches maximize GPU utilization and throughput, but single requests may wait longer.

**Rule of thumb:**
- Monitor GPU utilization. If <50% busy, increase batch size or timeout.
- If latency is >200ms unacceptable, reduce batch size and timeout.

### Memory and Batch Size

Memory required ≈ (model size) + (batch size × input size × 2–3 for computations).

Example: A 500MB model + batch 16 of 512×512×3 uint8 images:
- Model: 500 MB
- Input batch: 16 × 512 × 512 × 3 bytes ≈ 12 MB
- Activations and intermediates: ~50–100 MB
- **Total: ~600 MB**

Allocate accordingly in the model file's `resources.memory_gib`, and keep the worker pod's memory limit above it.

## Startup and Artifact Loading

If model startup is slow, check whether the artifact is large or split into multiple files.

For large exports, see [Troubleshooting: Large ONNX Model Export](troubleshooting.md#large-onnx-model-export-2gb).

If the model is loaded from MLflow, keep the artifact a single file: the `onnx` runtime opens the one file the loader downloads. Pin it with `loader.sha256` so a replaced artifact is refused instead of loaded.

## Session Options

ONNX Runtime session options control graph optimization and threading behavior.

### Key Options

The `onnx` runtime sets the session options before creating the session:

```python
import onnxruntime as ort

sess_options = ort.SessionOptions()

# Threading
sess_options.intra_op_num_threads = threads  # runtime.threads in the model file, default 1
sess_options.inter_op_num_threads = 1        # Batching happens outside the session

# Graph optimization
sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

# Execution mode
sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL  # Sequential = less overhead for small batches
```

Only `threads` is a model-file option. The others are fixed.

### Threading Strategy

The model host batches outside the session, so:

- `threads: 2–4`: Allow individual ops to use multiple threads. Keep it at most `resources.cpus`.
- `inter_op_num_threads = 1`: Different ops are not parallelized (Ray handles parallelism via replicas).

### Graph Optimization

`ORT_ENABLE_ALL` is always on and enables:

- Constant folding (pre-compute static values).
- Node fusion (combine multiple ops into one kernel).
- Layout optimization (reorder data for cache efficiency).

This has no runtime cost and can significantly speed up inference.

## Related Guides

- [Adding New Models](adding-models.md)
- [Deployment Guide](deployment-guide.md)
- [Configuration Reference](configuration-reference.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
