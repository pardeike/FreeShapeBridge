"""Orthographic software previews from FreeShape display meshes."""
import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from freeshape import kernel as K
from lib_gab import ToolError

from . import files, verification

VIEWS = {"front": (0, -1, 0), "top": (0, 0, 1), "right": (1, 0, 0), "isometric": (1, -1, 1)}
SIZE = 512


def rasterize(triangles, view, colors):
    eye = np.array(VIEWS[view], float)
    eye /= np.linalg.norm(eye)
    up = (0, 1, 0) if view == "top" else (0, 0, 1)
    right = np.cross(up, eye)
    right /= np.linalg.norm(right)
    screen = triangles @ np.stack([right, np.cross(right, eye), eye]).T
    bounds = screen.reshape(-1, 3)
    span = np.ptp(bounds[:, :2], axis=0).max()
    if not np.isfinite(screen).all() or span <= 0:
        raise ToolError("Unsupported mesh bounds.")
    screen -= (bounds.max(axis=0) + bounds.min(axis=0)) / 2
    screen *= (SIZE - 48) / span
    screen[:, :, :2] += SIZE / 2
    pixels = np.full((SIZE, SIZE, 3), 248, dtype=np.uint8)
    depth = np.full((SIZE, SIZE), -np.inf)
    for triangle, color in zip(screen, colors):
        a, b, c = triangle
        u, v = b-a, c-a
        normal = np.cross(u, v)
        if abs(normal[2]) < 1e-10:
            continue
        x0, y0 = np.floor(triangle[:, :2].min(axis=0)).astype(int)
        x1, y1 = np.ceil(triangle[:, :2].max(axis=0)).astype(int)
        y, x = np.ogrid[y0:y1, x0:x1]
        x, y = x + .5 - a[0], y + .5 - a[1]
        s = (x*v[1] - y*v[0])/normal[2]
        t = (y*u[0] - x*u[1])/normal[2]
        z = a[2] + s*u[2] + t*v[2]
        region = depth[y0:y1, x0:x1]
        visible = (s >= -1e-9) & (t >= -1e-9) & (s+t <= 1+1e-9) & (z > region)
        region[visible] = z[visible]
        normal *= np.sign(normal[2])/np.linalg.norm(normal)
        light = max(0., normal @ [-.4, -.7, .58])
        pixels[y0:y1, x0:x1][visible] = color * (.46 + .54*light)
    from PySide6.QtGui import QImage
    return QImage(pixels.data, SIZE, SIZE, SIZE*3, QImage.Format.Format_RGB888).copy()


def render(doc, part_ids, view, filename):
    path = files.workspace_file(filename, {".png"})
    ids = verification.strings(part_ids, "part IDs")
    if len(ids) > 16 or set(ids) - doc.state.parts.keys() or not isinstance(view, str) or view not in VIEWS:
        raise ToolError("Choose a supported view and up to 16 current parts.")
    meshes = [K.tessellate(BRepBuilderAPI_Copy(doc.state.parts[pid].shape).Shape()) for pid in ids]
    if not 0 < sum(len(m.tris) for m in meshes) <= 30000:
        raise ToolError("Unsupported preview. Select between 1 and 30000 triangles.")
    # Distinguish flush parts even when adjacent faces have identical normals.
    palette = np.array([[63, 135, 192], [105, 197, 192], [235, 171, 83], [166, 135, 200]])
    colors = np.repeat(palette[np.arange(len(ids)) % len(palette)], [len(m.tris) for m in meshes], axis=0)
    image = rasterize(np.concatenate([m.verts[m.tris] for m in meshes]), view, colors)
    def write(target):
        if not image.save(str(target), "PNG"):
            raise ToolError("PNG encoding unavailable.")
    files.publish_new(path, write)
    return dict(filename=path.name, view=view, part_ids=ids, revision=verification.revision(doc),
                width=SIZE, height=SIZE)
