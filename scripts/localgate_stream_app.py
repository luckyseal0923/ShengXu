"""Optional single-process entry point, run from the LocalGate runtime directory."""
import app as gate
from server.stream_gateway import install

install(gate)
app = gate.app
