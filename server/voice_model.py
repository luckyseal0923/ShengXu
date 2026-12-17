"""Chinese CAM++ through LocalGate, with a cheap local signal-quality check."""
from server import localgate


def configured():
    return localgate.CAMPPLUS in localgate.models()


def vector(pcm, minimum):
    """Reject short, quiet or badly clipped signals. The model sees at most 8 seconds."""
    import numpy as np
    if len(pcm) > 8 * 16000 * 2 or len(pcm) % 2:
        return None
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    blocks = x[:len(x)//320*320].reshape(-1,320)
    if not len(blocks) or np.mean(np.abs(x) > .995) > .1:
        return None
    rms = np.sqrt(np.mean(blocks**2, axis=1))
    voiced = np.flatnonzero(rms > max(.003, np.percentile(rms,95)*.08))
    if len(voiced) < minimum*50:
        return None
    result = localgate.audio("speaker-embeddings", localgate.CAMPPLUS, localgate.wav(pcm), minimum=minimum)
    if result.get("embedding") is None:
        return None
    v = np.asarray(result["embedding"], dtype=np.float32)
    if v.ndim != 1 or not 2 <= len(v) <= 4096:
        raise ValueError("Invalid LocalGate speaker embedding")
    norm = np.linalg.norm(v)
    if not np.isfinite(norm) or norm < 1e-6:
        return None
    return v/norm
