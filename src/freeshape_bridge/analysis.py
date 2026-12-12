"""Run FreeShape's own solver on a revision-bound snapshot outside UI dispatch."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from freeshape import kernel as K
from lib_gab import Tool, ToolError

from . import geometry, manufacturing, topology, verification
from .assertions import number


def snapshot(doc, folder, model, part_id, material, fixed_faces, loaded_faces,
             mesh_size_mm=None, **loads):
    from freeshape import simulation as sim
    if not isinstance(material, str) or material not in sim.MATERIALS:
        raise ToolError("Choose a material from the tool schema.")
    shape = geometry._part(doc, part_id).shape
    if len(K.solids(shape)) != 1 or not K.is_valid(shape):
        raise ToolError("Simulation requires one valid solid.")
    fixed = verification.strings(fixed_faces, "fixed faces")
    loaded = verification.strings(loaded_faces, "loaded faces")
    manufacturing.faces(doc, part_id, fixed + loaded)
    supports = [int(i.rsplit("/", 1)[1]) for i in fixed]
    inputs = [int(i.rsplit("/", 1)[1]) for i in loaded]
    if mesh_size_mm is not None:
        manufacturing.positive(mesh_size_mm)
        lo, hi = K.bbox(shape)
        if mesh_size_mm < max(hi-lo)/50:
            raise ToolError("Use a mesh size of at least 1/50 of the largest extent.")
    if model == "stress":
        force = loads["force_n"]
        if not topology.vector(force) or not any(force):
            raise ToolError("Provide a nonzero force vector in N.")
        setup = sim.Setup(material=material, supports=supports, mesh_size=mesh_size_mm,
                          loads=[sim.Load(faces=inputs, force=tuple(force))])
        data = sim.setup_to_dict(setup)
    else:
        power, temp = loads["power_w"], loads["fixed_c"]
        if not number(power) or not 0 < power <= 1e9 or not number(temp) or not -273.15 < temp <= 1e6:
            raise ToolError("Provide positive power and a fixed temperature in Celsius.")
        setup = sim.HeatSetup(material=material, heat_faces=inputs, power=power, fixed_faces=supports,
                              fixed_temp=temp, h=0, emissivity=0, mesh_size=mesh_size_mm)
        data = sim.heat_setup_to_dict(setup)
    K.export_brep([shape], folder / "part.brep")
    (folder / "setup.json").write_text(json.dumps(data), encoding="utf-8")
    return dict(revision=verification.revision(doc), part_id=part_id, material=material)


def solve(folder, model):
    from freeshape import simulation as sim
    if getattr(sys, "frozen", False):
        args = ["--sim-worker"]
    else:
        args = (["-I"] if sys.flags.isolated else []) + ["-m", "freeshape.sim_worker"]
    try:
        proc = subprocess.run([sys.executable, *args, str(folder)], cwd=folder, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ToolError("Simulation exceeded 60 seconds. Try a coarser mesh.") from None
    error = folder / "error.txt"
    if error.exists():
        raise ToolError(error.read_text(encoding="utf-8")[:500])
    path = folder / "result.npz"
    if proc.returncode or not path.exists():
        raise ToolError(f"FreeShape solver stopped without a result (exit {proc.returncode}).")
    if model == "stress":
        r = sim.load_result(path)
        fields = dict(max_von_mises_mpa=r.max_von_mises, max_displacement_mm=r.max_displacement,
                      safety_factor=r.safety_factor)
    else:
        r = sim.load_any_result(path)
        fields = dict(min_c=r.min_temperature, max_c=r.max_temperature, heated_faces_mean_c=r.heat_face_temp)
    if not all(number(float(v)) for v in fields.values()):
        raise ToolError("Solver returned nonfinite results.")
    return dict(nodes=len(r.nodes), elements=len(r.tets), **fields)


def register(server, window, dispatch):
    from . import tools
    try:
        from freeshape import simulation as sim
    except ImportError:
        return
    if not hasattr(K, "export_brep"):
        return
    text = {"type": "string"}
    ids = dict(type="array", minItems=1, uniqueItems=True, items=text)
    common = dict(document_id=text, part_id=text, material={"enum": list(sim.MATERIALS)},
                  fixed_faces=ids, loaded_faces=ids)

    def add(model, description, **properties):
        schema = tools._schema(**common, **properties)
        schema["properties"]["mesh_size_mm"] = {"type": "number", "exclusiveMinimum": 0}

        def run(args):
            if not set(schema["required"]) <= args.keys() <= schema["properties"].keys():
                raise ToolError("Check simulation arguments.")
            with TemporaryDirectory() as job:
                folder = Path(job)
                def prepare():
                    doc = tools._document(window)
                    tools._require_edit(window, doc, args["document_id"])
                    return snapshot(doc, folder, model, **{k: v for k, v in args.items() if k != "document_id"})
                metadata = dispatch(prepare)
                return {**metadata, **solve(folder, model)}

        server.register_tool(Tool("simulation/"+model, description, schema, run))

    add("stress", "Linear static isotropic estimate. Use current topology face IDs, fixed supports and "
        "a total studio force in N distributed over loaded faces. Does not model print layers.",
        force_n=dict(type="array", minItems=3, maxItems=3, items={"type": "number"}))
    if hasattr(sim, "load_any_result"):
        add("heat", "Steady conduction with a fixed temperature and total heat input on disjoint topology "
            "face IDs. Other faces are insulated.", fixed_c={"type": "number"}, power_w={"type": "number"})
