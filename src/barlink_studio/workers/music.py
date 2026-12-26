"""Single-request, offline ACE adapter. Only a trusted Worker bootstrap injects model types."""
import gc
import json
import math
import time
import wave
from uuid import uuid4
from contextlib import ExitStack

from ..contracts import WorkerRole

ROLE = WorkerRole.MUSIC

STYLES = {
    "mystery": ("Suspenseful detective opening sting, subtle ticking pulse, muted low piano, "
                "delicate pizzicato, restrained tension, sparse instrumental underscore, no vocals", 96, "D minor"),
    "showcase": ("Light elegant product showcase underscore, soft brushed percussion, gentle electric "
                 "piano, muted guitar, spacious warm minimal arrangement, no vocals, room for narration",
                 106, "G major"),
}


def require(condition):
    if not condition:
        raise ValueError("music rejected")


class StageObserver:
    """One trusted channel per execution. Both ends use the same host monotonic clock."""

    def __init__(self, execution, exchange, record):
        require(type(execution) is str and bool(execution) and callable(exchange) and callable(record))
        self.execution = execution
        self.exchange, self.record = exchange, record
        self.sequence = 0
        self.last = 0
        self.sample_id = 0
        self.closed = False

    def __call__(self, phase, enter):
        require(not self.closed and (phase != "start" or not self.sequence))
        self.sequence += 1
        request = dict(execution=self.execution, sequence=self.sequence, phase=phase,
                       nonce=uuid4().hex, requested=time.perf_counter())
        log = dict(request=request, enter=enter, reason="transport")
        if phase == "exit":
            self.closed = True
        try:
            row = self.exchange(dict(request))
            received = time.perf_counter()
            log.update(received=received, reason="binding")
            require(type(row) is dict and row.get("request") == request
                    and type(row["request"].get("sequence")) is int and row.get("event") == phase)
            begin, end = row.get("qpc"), row.get("sampleEnd")
            log.update(reason="freshness", sampleStart=begin, sampleEnd=end)
            require(all(type(t) in (int, float) and math.isfinite(t) for t in (begin, end))
                    and max(request["requested"], self.last) < begin <= end <= received
                    and received - request["requested"] <= 3)
            number, observed = row.get("sampleID"), row.get("systemEnd")
            require(type(number) is int and number > self.sample_id
                    and type(observed) in (float, int) and math.isfinite(observed)
                    and begin <= observed <= end)
            log["sampleID"] = number
            self.last, self.sample_id = end, number
            log["reason"] = "authority"
            require(row.get("authorized") is True and row.get("monitor") is True)
            log["reason"] = "budget"
            _budget(row, phase, enter)
            log["reason"] = "pass"
        except BaseException as error:
            log["error"] = type(error).__name__
            if isinstance(error, TimeoutError):
                log["reason"] = "timeout"
            raise
        finally:
            log["decision"] = time.perf_counter()
            self.record(log)


def checkpoint(runtime, phase, *, enter=False):
    channel = runtime.observe
    require(type(channel) is StageObserver)
    channel(phase, enter)


def _budget(sample, phase, enter):
    """Read the trusted supervisor channel, never worker progress. Missing budgets deny entry.

    MiB, host monotonic clock. Each forecast covers the remaining segment, including
    transient copies. Separate uncertainty bounds are mandatory for every resource.
    """
    now = time.perf_counter()
    require(type(sample) is dict and sample.get("event") == phase
            and sample.get("monitor") is True and sample.get("volume") is True
            and sample.get("authorized") is True and type(sample.get("lanes")) is int
            and sample["lanes"] == 1)

    def value(key):
        n = sample.get(key)
        require(type(n) in (int, float) and math.isfinite(n) and n >= 0)
        return n

    require(0 <= now - value("qpc") <= 3 and 0 <= now - value("hostQpc") <= 15
            and value("tempC") < 82 and value("cpu") <= (70 if phase == "start" else 90)
            and 0 < value("fraction") <= .52 and value("encoder") == 0)
    require(value("peakCommit") >= value("private") and value("peakWS") >= value("ws")
            and value("jobPeak") >= value("job") > 0)
    require(value("commitLimit") - value("commitTotal") >= 4096 * 2**20
            and value("freeF") >= 10 * 2**30)
    free = (value("availMiB"), (value("commitLimit") - value("commitTotal")) / 2**20,
            value("gpuFreeMiB"))
    for name, margin, floor in zip(("ram", "commit", "gpu"), free, (4096, 4096, 1536)):
        require(margin >= floor)
        if enter:
            require(sample.get("forecast") == phase and sample.get("bounded") is True)
            uncertainty = value(name + "Error")
            require(uncertainty > 0 and margin >= floor + value(name + "Rise") + uncertainty)


def inputs(spec, catalogue, runtime, hold):
    require(runtime.revision == spec["engine"] and catalogue.digest == spec["snapshot"])
    keys = {23: "config", 26: "tokenizer", 29: "config", 32: "tensor", 33: "config",
            34: "weight", 35: "weight", 36: "weight"}
    return {k: hold.enter_context(catalogue.resolve(f"P{k:03}", "ace_"+role, runtime.model,
                                                    spec["snapshot"], purpose="music"))
            for k, role in keys.items()}


def encode(spec, paths, rt):
    checkpoint(rt, "encode", enter=True)
    torch = rt.torch
    tokenizer = rt.Tokenizer(tokenizer_file=str(paths[26]))
    desc, bpm, key = STYLES[spec["style"]]
    caption = ("# Instruction\nFill the audio semantic mask based on the given conditions:\n\n"
               f"# Caption\n{desc}\n\n# Metas\n- bpm: {bpm}\n- timesignature: 4\n"
               f"- keyscale: {key}\n- duration: {spec['requested']} seconds\n<|endoftext|>")
    lyrics = "# Languages\nunknown\n\n# Lyric\n[Instrumental]<|endoftext|>"
    model = load(rt, paths, 23, 34, rt.TextConfig, rt.Text)
    checkpoint(rt, "text_transfer", enter=True)
    model.to(rt.device)
    checkpoint(rt, "text_forward", enter=True)
    a, b = [tokenizer(text, return_tensors="pt").input_ids.to(rt.device) for text in (caption, lyrics)]
    return dict(text_hidden_states=model(a, use_cache=False).last_hidden_state,
                text_attention_mask=torch.ones_like(a),
                lyric_hidden_states=model.get_input_embeddings()(b),
                lyric_attention_mask=torch.ones_like(b))


def load(rt, paths, cfg, weights, config_class, model_class):
    data = json.loads(paths[cfg].read_bytes())
    data.pop("auto_map", None)
    config = config_class.from_dict(data)
    prefix = "dit" if weights == 35 else "text"
    checkpoint(rt, prefix + "_read", enter=True)
    # Pinned safetensors backend. Keep the original class and Transformers loading semantics.
    state = rt.load_file(str(paths[weights]), backend="pread")
    checkpoint(rt, prefix + "_construct", enter=True)
    model, info = model_class.from_pretrained(
        None, config=config, state_dict=state, local_files_only=True,
        dtype=rt.torch.bfloat16, attn_implementation="sdpa", output_loading_info=True)
    require(not any(info.get(k) for k in ("missing_keys", "unexpected_keys", "mismatched_keys", "error_msgs")))
    del state
    checkpoint(rt, prefix + "_constructed")
    return model.train(False)


def diffuse(spec, paths, rt, conditions, report):
    torch, device = rt.torch, rt.device
    checkpoint(rt, "condition", enter=True)
    silence = torch.load(paths[32], map_location="cpu", weights_only=True)
    require(type(silence) is torch.Tensor and silence.shape == (1, 64, 15000)
            and silence.dtype == torch.float32 and torch.isfinite(silence).all())
    silence = silence.transpose(1, 2).contiguous().to(device, torch.bfloat16)
    source = silence[:, :spec["requested"]*25].clone()
    model = load(rt, paths, 29, 35, rt.Config, rt.Model)
    layers = model.decoder.layers
    require(len(layers) == 24)
    # Retain CPU-backed weights. Bring only the current offloaded layer to the device.
    split = 10
    held = list(layers)[split:]
    for index in range(split, len(layers)):
        layers[index] = torch.nn.Identity()
    checkpoint(rt, "dit_transfer", enter=True)
    model.to(device)
    checkpoint(rt, "hooks", enter=True)
    for index, layer in enumerate(held, split):
        layers[index] = rt.offload(layer, execution_device=device, offload_buffers=True)
    checkpoint(rt, "hooks_ready")
    steps = []

    def progress(module, args, result):
        torch.cuda.synchronize()
        steps.append(len(steps)+1)
        report("step", steps[-1])
        checkpoint(rt, "step_" + str(steps[-1]), enter=True)

    model.decoder.register_forward_hook(progress)
    report("loaded", len(held))
    checkpoint(rt, "inference", enter=True)
    report("inference", 1)
    checkpoint(rt, "call", enter=True)
    out = model.generate_audio(
        **conditions, refer_audio_acoustic_hidden_states_packed=silence[:, :750].clone(),
        refer_audio_order_mask=torch.zeros(1, device=device, dtype=torch.long), src_latents=source,
        chunk_masks=torch.ones_like(source), is_covers=torch.zeros(1, device=device, dtype=torch.long),
        silence_latent=silence, precomputed_lm_hints_25Hz=source, seed=spec["seed"],
        infer_steps=spec["steps"], dcw_enabled=False)
    require(len(steps) == spec["steps"])
    x = out["target_latents"]
    require(x.shape == source.shape and torch.isfinite(x).all())
    report("generated", len(steps))
    return x.transpose(1, 2).float().contiguous()


def decode(paths, rt, x, report):
    checkpoint(rt, "vae", enter=True)
    config = json.loads(paths[33].read_bytes())
    require(config["sampling_rate"] == 48000 and config["audio_channels"] == 2)
    config.pop("_name_or_path", None)
    with rt.torch.device("meta"):
        vae = rt.Vae.from_config(config)
    checkpoint(rt, "vae_read", enter=True)
    state = rt.load_file(str(paths[36]), backend="pread")
    checkpoint(rt, "vae_assign", enter=True)
    vae.load_state_dict(state, strict=True, assign=True)
    del state
    checkpoint(rt, "vae_transfer", enter=True)
    vae.train(False).float().to(rt.device)
    checkpoint(rt, "vae_decode", enter=True)
    length = x.shape[-1]
    blocks = []
    for first in range(0, length, 100):
        a, b = max(0, first-25), min(length, first+100)
        y = vae.decode(x[:, :, a:b+25]).sample
        blocks.append(y[0, :, (first-a)*1920:(b-a)*1920].cpu())
        report("decode", b)
        checkpoint(rt, "block_" + str(b), enter=True)
    return rt.torch.cat(blocks, dim=1).T.contiguous().numpy()


def generate(spec, catalogue, runtime, sink, report):
    require(type(spec["samples"]) is type(spec["rate"]) is int and
            0 < spec["samples"] <= 60*spec["rate"] and spec["style"] in STYLES
            and spec["requested"] == max(4, (spec["samples"]+spec["rate"]-1)//spec["rate"])
            and spec["usable"] == (spec["samples"]*48000+spec["rate"]-1)//spec["rate"]
            and spec["steps"] == 8 and spec["parameters"] == "instrumental-v1-8step-sdpa-pcm16")
    try:
        checkpoint(runtime, "start", enter=True)
        result = _run(spec, catalogue, runtime, sink, report)
    except BaseException as primary:
        try:
            checkpoint(runtime, "exit")
        except BaseException as secondary:
            primary.add_note("Exit check also failed: " + type(secondary).__name__)
        raise
    checkpoint(runtime, "exit")
    return result


def _run(spec, catalogue, runtime, sink, report):
    with ExitStack() as hold:
        paths = inputs(spec, catalogue, runtime, hold)
        rt = runtime
        report("pinned", len(paths))
        with rt.torch.inference_mode():
            conditions = encode(spec, paths, rt)
            gc.collect()
            rt.torch.cuda.empty_cache()
            checkpoint(rt, "encoded")
            report("encoded", 1)
            x = diffuse(spec, paths, rt, conditions, report)
            del conditions
            gc.collect()
            rt.torch.cuda.empty_cache()
            raw = decode(paths, rt, x, report)
        checkpoint(rt, "quantize", enter=True)
        np = rt.numpy
        require(raw.shape == (48000*spec["requested"], 2) and np.isfinite(raw).all())
        peak = float(np.max(np.abs(raw)))
        require(1e-5 < peak < 8)
        gain = min(1., .89/peak)
        pcm = np.rint(raw.astype(np.float64)*(gain*32767)).astype("<i2")
        stats = dict(raw=rt.sha(raw.tobytes()), peak=peak, gain=gain, pcm=rt.sha(pcm.tobytes()),
                     rms=float(np.sqrt(np.mean(raw.astype(np.float64)**2))), finite=True)
        report("quantize", stats)
        checkpoint(rt, "write", enter=True)
        with wave.open(sink, "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", ""))
            wav.writeframes(pcm.tobytes())
        sink.flush()
        checkpoint(rt, "written")
        report("written", len(pcm))
