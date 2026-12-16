import { memo, useMemo } from "react";
import * as THREE from "three";

export type View = "iso" | "top" | "bottom" | "front" | "back" | "right" | "left";

const FACES: { v: Exclude<View, "iso">; label: string; t: string }[] = [
  { v: "front", label: "Front", t: "translateZ(var(--h, 24px))" },
  { v: "back", label: "Back", t: "rotateY(180deg) translateZ(var(--h, 24px))" },
  { v: "right", label: "Right", t: "rotateY(90deg) translateZ(var(--h, 24px))" },
  { v: "left", label: "Left", t: "rotateY(-90deg) translateZ(var(--h, 24px))" },
  { v: "top", label: "Top", t: "rotateX(90deg) translateZ(var(--h, 24px))" },
  { v: "bottom", label: "Bottom", t: "rotateX(-90deg) translateZ(var(--h, 24px))" },
];

/** CSS 3D cube that follows the camera; click a face to look along it. */
export const ViewCube = memo(function ViewCube(props: { quat: THREE.Quaternion; onView: (v: View) => void }) {
  const { x, y, z, w } = props.quat;
  const transform = useMemo(() => {
    const valid = Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z) && Number.isFinite(w);
    const q = valid ? new THREE.Quaternion(x, y, z, w) : new THREE.Quaternion();
    if (q.lengthSq() < 1e-12) q.identity();
    else q.normalize().invert();
    const e = new THREE.Matrix4().makeRotationFromQuaternion(q).elements.slice();
    // three is Y-up, CSS is Y-down: conjugate by diag(1,-1,1,1)
    for (let col = 0; col < 4; col++) for (let row = 0; row < 4; row++) if ((row === 1) !== (col === 1)) e[col * 4 + row] = -e[col * 4 + row];
    return `matrix3d(${e.map((val) => (Number.isFinite(val) ? val : 0).toFixed(6)).join(",")})`;
  }, [x, y, z, w]);
  return (
    <div className="viewcube" role="group" aria-label="View cube">
      <div className="vc-stage">
        <div className="vc-cube" style={{ transform }}>
          {FACES.map((f) => (
            <button key={f.v} type="button" className="vc-face" style={{ transform: f.t }} onClick={() => props.onView(f.v)} title={`${f.label} view`}>
              {f.label}
            </button>
          ))}
        </div>
      </div>
      <button type="button" className="btn small vc-iso" onClick={() => props.onView("iso")} title="Isometric view">Iso</button>
    </div>
  );
}, (prev, next) =>
  prev.onView === next.onView
  && prev.quat.x === next.quat.x
  && prev.quat.y === next.quat.y
  && prev.quat.z === next.quat.z
  && prev.quat.w === next.quat.w);
