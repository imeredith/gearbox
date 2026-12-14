use crate::crystal::{Geometry, ReadMode, discard_marked, face_triangles, next_age};
use crate::crystal_cleanup::{Mesh, Slots};
use crate::crystal_modifiers::{Layer, in_group};
use crate::reader_math::{angle_approx, matrix_to_quat_values, maxss, minss, quat_matrix};
use anyhow::{Result, bail, ensure};

#[derive(Clone, Copy, Debug)]
struct Frame {
    rotation: [f32; 9],
    position: [f32; 3],
    parameter: f32,
}
pub(crate) const EPS: f32 = 0.00001;
const TINY: f32 = 1.0e-10;
fn cross(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}
pub(crate) fn length(p: [f32; 3]) -> f32 {
    (p[1] * p[1] + p[0] * p[0] + p[2] * p[2]).sqrt()
}
pub(crate) fn difference(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    std::array::from_fn(|i| a[i] - b[i])
}
pub(crate) fn near(a: f32, b: f32) -> bool {
    (a - b).abs() <= maxss(1.0, maxss(a.abs(), b.abs())) * EPS
}
fn normalize(mut p: [f32; 3], y_first: bool) -> [f32; 3] {
    let n = if y_first {
        p[1] * p[1] + p[0] * p[0] + p[2] * p[2]
    } else {
        p[0] * p[0] + p[1] * p[1] + p[2] * p[2]
    };
    if n > TINY && n < f32::MAX {
        let inv = 1.0 / n.sqrt();
        p = p.map(|v| v * inv);
    }
    p
}
fn basis(forward: [f32; 3], up: [f32; 3]) -> Result<[f32; 9]> {
    let right = cross(up, forward);
    let n = right[1] * right[1] + right[0] * right[0] + right[2] * right[2];
    ensure!(n > TINY && n < f32::MAX, "degenerate crystal deformation frame");
    let right = normalize(right, true);
    let forward = normalize(forward, false);
    let up = cross(forward, right);
    Ok([right[0], up[0], forward[0], right[1], up[1], forward[1], right[2], up[2], forward[2]])
}
fn column(r: [f32; 9], i: usize) -> [f32; 3] {
    [r[i], r[3 + i], r[6 + i]]
}
fn point(r: [f32; 9], p: [f32; 3]) -> [f32; 3] {
    std::array::from_fn(|i| (r[i * 3 + 1] * p[1] + r[i * 3] * p[0]) + r[i * 3 + 2] * p[2])
}
fn tangent(angle: f32) -> f32 {
    let mut x = angle.abs();
    let mut n = (x * 1.2732395).floor() as i32;
    if n & 1 != 0 {
        n += 1;
    }
    let nf = n as f32;
    x = ((x - nf * 0.7853981) - nf * 3.7748947e-8) - nf * 2.6951515e-15;
    let z = x * x;
    if z > 1.0e-14 {
        let numerator = ((1153516.6 - z * 13093.694) * z - 17956526.0) * z;
        let denominator = (((z + 13681.296) * z - 1320892.4) * z + 25008380.0) * z - 53869576.0;
        x = (numerator / denominator) * x + x;
    }
    if n & 2 != 0 {
        x = -1.0 / x;
    }
    if angle < 0.0 { -x } else { x }
}
fn handles(a: Frame, b: Frame, limit: f32) -> Result<([f32; 3], [f32; 3])> {
    let f0 = column(a.rotation, 2);
    let f1 = column(b.rotation, 2);
    let axis = cross(f1, f0);
    let axis_n = axis[1] * axis[1] + axis[0] * axis[0] + axis[2] * axis[2];
    let (h0, h1) = if axis_n <= TINY {
        let h = length(difference(b.position, a.position)) * 0.3;
        (h, h)
    } else {
        let u = cross(f0, axis);
        let v = cross(f1, axis);
        let d = difference(b.position, a.position);
        let delta = difference(u, v).map(f32::abs);
        let (det, n0, n1) = if delta[0] >= delta[2] && delta[1] >= delta[2] {
            (v[1] * u[0] - v[0] * u[1], d[0] * v[1] - d[1] * v[0], d[1] * u[0] - d[0] * u[1])
        } else if delta[0] >= delta[1] && delta[2] >= delta[1] {
            (v[2] * u[0] - v[0] * u[2], d[0] * v[2] - d[2] * v[0], d[2] * u[0] - d[0] * u[2])
        } else {
            (v[2] * u[1] - v[1] * u[2], d[1] * v[2] - d[2] * v[1], d[2] * u[1] - d[1] * u[2])
        };
        ensure!(
            det.abs() * 100000.0 > n0.abs() && det.abs() * 100000.0 > n1.abs(),
            "singular crystal deformation handles"
        );
        let inv = 1.0 / det;
        let h0 = minss((inv * n0).abs(), limit);
        let h1 = minss((inv * n1).abs(), limit);
        let c = cross(f1, f0);
        let dot = (f0[0] * f1[0] + f0[1] * f1[1]) + f0[2] * f1[2];
        let c_len = (c[1] * c[1] + c[0] * c[0] + c[2] * c[2]).sqrt();
        let factor = tangent(angle_approx(c_len, dot) * 0.25) * 1.3333334;
        ((factor * h1).abs(), (factor * h0).abs())
    };
    Ok((
        std::array::from_fn(|i| a.position[i] + f0[i] * h0),
        std::array::from_fn(|i| b.position[i] - f1[i] * h1),
    ))
}
fn transform_frames(frames: &mut [Frame], guides: &[Frame], limit: f32) -> Result<()> {
    let first = frames[0];
    let mut path = vec![Frame { rotation: quat_matrix(matrix_to_quat_values(first.rotation)), ..first }];
    path.extend_from_slice(guides);
    let mut distances = vec![0.0f32];
    for pair in path.windows(2) {
        distances.push(distances.last().unwrap() + length(difference(pair[1].position, pair[0].position)));
    }
    let total = *distances.last().unwrap();
    ensure!(total.is_finite() && total > 0., "invalid crystal deformation guide length {total}");
    let distances: Vec<_> = distances.iter().map(|v| v / total).collect();
    ensure!(distances.windows(2).all(|d| d[0] < d[1]), "invalid crystal deformation guide segment");
    for f in frames {
        let (segment, t) = if f.parameter <= 0.0 {
            (1, 0.0)
        } else if f.parameter >= 1.0 {
            (path.len() - 1, 1.0)
        } else {
            let i = distances.partition_point(|&d| d <= f.parameter).min(path.len() - 1);
            (i, (f.parameter - distances[i - 1]) / (distances[i] - distances[i - 1]))
        };
        let (a, b) = (path[segment - 1], path[segment]);
        let (h0, h1) = handles(a, b, limit)?;
        let s = 1.0 - t;
        f.position = if t.abs() < EPS {
            a.position
        } else if s.abs() < EPS {
            b.position
        } else {
            let ratio = t / s;
            let s3 = (s * s) * s;
            let a1 = (s3 * ratio) * 3.0;
            let a2 = ((s3 * ratio) * ratio) * 3.0;
            let a3 = ratio * ((s3 * ratio) * ratio);
            std::array::from_fn(|i| {
                (((a.position[i] * s3 + 0.0) + a1 * h0[i]) + a2 * h1[i]) + b.position[i] * a3
            })
        };
        let a0 = (s * s) * -3.0;
        let mix = (s * 6.0) * t;
        let a1 = (s * s) * 3.0 - mix;
        let a3 = (t * t) * 3.0;
        let a2 = mix - a3;
        let tangent = std::array::from_fn(|i| {
            (((a.position[i] * a0 + 0.0) + h0[i] * a1) + h1[i] * a2) + b.position[i] * a3
        });
        let tangent = normalize(tangent, false);
        let up0 = column(a.rotation, 1);
        let up1 = column(b.rotation, 1);
        let up = normalize(std::array::from_fn(|i| (up1[i] - up0[i]) * t + up0[i]), true);
        f.rotation = basis(tangent, up)?;
    }
    Ok(())
}

fn bounds(positions: &[[f32; 3]]) -> ([f32; 3], [f32; 3], [f32; 3]) {
    let mut lo = [f32::MAX; 3];
    let mut hi = [-f32::MAX; 3];
    for p in positions {
        for i in 0..3 {
            lo[i] = minss(p[i], lo[i]);
            hi[i] = maxss(p[i], hi[i]);
        }
    }
    let half = std::array::from_fn(|i| (hi[i] - lo[i]) * 0.5);
    let center = std::array::from_fn(|i| (lo[i] + hi[i]) * 0.5);
    // The exporter rounds the half extent before adding it to the lower bound.
    (center, half, std::array::from_fn(|i| lo[i] + half[i]))
}
#[derive(Clone, Copy, Debug)]
struct LocalPoint {
    position: [f32; 3],
    frame: usize,
}
fn source_frames(
    positions: &[[f32; 3]],
    anchor: [f32; 3],
    direction: [f32; 3],
    width: f32,
) -> Result<(Vec<Frame>, Vec<LocalPoint>, f32)> {
    let (mut center, mut half, _) = bounds(positions);
    for i in 0..3 {
        if half[i] == 0.0 && direction[i] != 0.0 {
            half[i] = 0.5;
            center[i] += direction[i] * 0.5;
        }
    }
    let mut start = std::array::from_fn::<_, 3, _>(|i| center[i] - half[i]);
    let mut end = std::array::from_fn::<_, 3, _>(|i| center[i] + half[i]);
    let axis = if direction[0] == 0.0 { 2 } else { 0 };
    if direction[axis] < 0.0 {
        std::mem::swap(&mut start[axis], &mut end[axis]);
    }
    let delta = std::array::from_fn::<_, 3, _>(|i| if i == axis { end[i] - start[i] } else { 0.0 });
    let origin = std::array::from_fn::<_, 3, _>(|i| if i == axis { start[i] } else { anchor[i] });
    let len = (delta[2] * delta[2] + delta[0] * delta[0]).sqrt();
    ensure!(len.is_finite() && len > 0., "invalid crystal deformation source length {len}");
    let inv = 1.0 / (len * len);
    let coefficients = [inv * delta[0], inv * delta[2]];
    let rotation = basis(direction, [0.0, 1.0, 0.0])?;
    let transpose = std::array::from_fn(|i| rotation[(i % 3) * 3 + i / 3]);
    let mut frames = Vec::<Frame>::new();
    let mut points = Vec::new();
    for &p in positions {
        let t = (p[2] - start[2]) * coefficients[1] + (p[0] - start[0]) * coefficients[0];
        ensure!(t.is_finite(), "non-finite crystal deformation parameter");
        let plane = [delta[0] * t + origin[0], t * 0.0 + origin[1], t * delta[2] + origin[2]];
        let index =
            frames.iter().position(|f| (0..3).all(|i| near(f.position[i], plane[i]))).unwrap_or_else(|| {
                let i = frames.len();
                frames.push(Frame { rotation, position: plane, parameter: t });
                i
            });
        points.push(LocalPoint { position: point(transpose, difference(p, plane)), frame: index });
    }
    let mut order: Vec<_> = (0..frames.len()).collect();
    order.sort_by(|&a, &b| frames[a].parameter.partial_cmp(&frames[b].parameter).unwrap());
    let mut remap = vec![0; frames.len()];
    for (new, &old) in order.iter().enumerate() {
        remap[old] = new;
    }
    frames = order.iter().map(|&i| frames[i]).collect();
    for p in &mut points {
        p.frame = remap[p.frame];
    }
    let first = frames[0].position;
    let length = (delta[0] * delta[0] + 0.0 + delta[2] * delta[2]).sqrt();
    for f in &mut frames {
        let scale = width / length;
        f.position = [
            (scale * delta[0]) * f.parameter + first[0],
            (scale * 0.0) * f.parameter + first[1],
            (scale * delta[2]) * f.parameter + first[2],
        ];
    }
    Ok((frames, points, len))
}
fn arc_length(frames: &[Frame]) -> f32 {
    frames.windows(2).fold(0.0, |sum, p| sum + length(difference(p[0].position, p[1].position)))
}
fn apply_frames(frames: &[Frame], points: &[LocalPoint]) -> Vec<[f32; 3]> {
    points
        .iter()
        .map(|p| {
            let f = frames[p.frame];
            let v = point(f.rotation, p.position);
            std::array::from_fn(|i| v[i] + f.position[i])
        })
        .collect()
}

#[derive(Clone)]
pub(crate) struct Deformation {
    mode: ReadMode,
    center: [f32; 3],
    half: [f32; 3],
    transform: [f32; 12],
    guides: Vec<[f32; 12]>,
}
pub(crate) fn read(r: &mut gearbox_gbx::reader::Reader<'_>, mode: ReadMode) -> Result<Deformation> {
    ensure!(r.u32()? == 0, "crystal deformation version");
    let center = r.vec3()?;
    let half = r.vec3()?;
    let mut transform = [0.; 12];
    for v in &mut transform {
        *v = r.f32()?;
    }
    let mut guides = Vec::new();
    for _ in 0..r.len()? {
        let mut g = [0.; 12];
        for v in &mut g {
            *v = r.f32()?;
        }
        guides.push(g);
    }
    Ok(Deformation { mode, center, half, transform, guides })
}
pub(crate) fn apply_layers(
    geometry: &mut [Geometry],
    layers: &[Layer],
    refs: &[(u32, Option<String>)],
    modifier: &Deformation,
    trigger: bool,
    slots: &mut Slots,
) -> Result<()> {
    let mut selected = Vec::new();
    for (group, id) in refs {
        if let Some((_, groups, _, index)) = layers.iter().find(|l| &l.0 == id && l.2 == trigger)
            && let Some(group) = groups.iter().position(|g| g == group)
        {
            selected.push((*index, group));
        }
    }
    if modifier.mode == ReadMode::Collision {
        return apply(geometry, &selected, modifier, slots);
    }
    apply_compiled(geometry, selected, modifier)
}

fn apply_compiled(
    geometry: &mut [Geometry],
    mut selected: Vec<(usize, usize)>,
    modifier: &Deformation,
) -> Result<()> {
    let mut seen = std::collections::HashSet::new();
    selected.retain(|&group| seen.insert(group));
    let mut cursor = 0;
    while cursor < selected.len() {
        let (index, parent) = selected[cursor];
        for (group, &p) in geometry[index].group_parents.iter().enumerate() {
            if p as usize == parent && seen.insert((index, group)) {
                selected.push((index, group));
            }
        }
        cursor += 1;
    }
    apply(geometry, &selected, modifier, &mut Slots::default())
}

fn apply(
    geometry: &mut [Geometry],
    selected: &[(usize, usize)],
    modifier: &Deformation,
    slots: &mut Slots,
) -> Result<()> {
    if modifier.mode == ReadMode::Collision && !slots.unknown {
        slots.sync(geometry);
    }
    let mut ids = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut source_faces = Vec::new();
    for (part, &(index, group)) in selected.iter().enumerate() {
        let g = &geometry[index];
        let first = source_faces.len();
        for (f, &fg) in g.face_groups.iter().enumerate() {
            if fg == group || (modifier.mode == ReadMode::Collision && in_group(&g.group_parents, fg, group))
            {
                source_faces.push((part, f));
                for &v in &g.faces[f].0 {
                    if seen.insert((index, v)) {
                        ids.push((index, v));
                    }
                }
            }
        }
        if modifier.mode == ReadMode::Collision {
            source_faces[first..].reverse();
        }
    }
    if ids.is_empty() {
        return Ok(());
    }
    // The compiler cleans each visit on its own. The collision loader keeps
    // every copy in its source group and cleans each distinct group once.
    let mut parts = selected.to_vec();
    if modifier.mode == ReadMode::Collision {
        parts.clear();
        for (part, f) in &mut source_faces {
            let index = selected[*part].0;
            let owner = (index, geometry[index].face_groups[*f]);
            *part = parts.iter().position(|&p| p == owner).unwrap_or_else(|| {
                parts.push(owner);
                parts.len() - 1
            });
        }
    }
    ensure!(!modifier.guides.is_empty(), "crystal deformation needs at least one explicit guide");
    let at = |&(i, v): &(usize, u32)| geometry[i].positions[v as usize];
    let positions: Vec<_> = ids.iter().map(at).collect();
    let (mut center, mut half, export_center) = bounds(&positions);
    let forward = column(modifier.transform[..9].try_into().unwrap(), 2);
    for i in 0..3 {
        if half[i] == 0.0 && forward[i] != 0.0 {
            half[i] = 0.05;
            center[i] += forward[i] * 0.05;
        }
    }
    let mut guides = modifier.guides.clone();
    if modifier.half[0] >= 0.0
        && !(0..3).all(|i| near(modifier.center[i], center[i]))
        && !(0..3).all(|i| near(modifier.half[i], half[i]))
    {
        let scale: [f32; 3] = std::array::from_fn(|i| half[i] / modifier.half[i]);
        for guide in &mut guides {
            for i in 0..3 {
                guide[9 + i] = (guide[9 + i] - modifier.center[i]) * scale[i] + center[i];
            }
        }
    }
    let axis = if forward[2].abs() > forward[0].abs() { 2 } else { 0 };
    let mut direction = [0.; 3];
    direction[axis] = if forward[axis].is_sign_negative() { -1.0 } else { 1.0 };
    let anchor = std::array::from_fn(|i| center[i] - half[i] * direction[i]);
    let width = ((half[1] + half[1]) * direction[1]
        + (half[0] + half[0]) * direction[0]
        + (half[2] + half[2]) * direction[2])
        .abs();
    let guides: Vec<_> = guides
        .iter()
        .map(|g| Frame {
            rotation: quat_matrix(matrix_to_quat_values(g[..9].try_into().unwrap())),
            position: g[9..].try_into().unwrap(),
            parameter: 0.,
        })
        .collect();
    let (mut frames, _, limit) = source_frames(&positions, anchor, direction, width)?;
    transform_frames(&mut frames, &guides, limit)?;
    let arc = arc_length(&frames);
    ensure!(arc.is_finite() && arc > 0., "invalid crystal deformation arc length {arc}");
    // A guide shorter than half a tile moves the source instead of replacing it with copies.
    let repeats = if width == 0.0 { 1 } else { (arc / width).round() as usize };
    let copies = repeats.max(1);
    ensure!(copies <= u32::MAX as usize / ids.len(), "crystal deformation vertex count exceeds u32 indices");
    if modifier.mode == ReadMode::Collision && repeats == 0 {
        // Without a repeat each original face moves once, even if its group is listed twice.
        // The first vertex on each nearly coincident plane in traversal order sets its frame.
        let mut visited = std::collections::HashSet::new();
        source_faces.retain(|&(part, f)| visited.insert((parts[part].0, f)));
        ids.clear();
        for &(part, face) in &source_faces {
            let index = parts[part].0;
            for &v in &geometry[index].faces[face].0 {
                if seen.remove(&(index, v)) {
                    ids.push((index, v));
                }
            }
        }
        // The cleanup then visits the faces by age, as they were not created again.
        source_faces.sort_unstable_by_key(|&(part, f)| geometry[parts[part].0].ages[f]);
    } else if modifier.mode == ReadMode::Collision {
        ids.sort_unstable_by(|a, b| b.cmp(a));
    } else {
        ids.sort_unstable();
    }
    let source_map: std::collections::HashMap<_, _> =
        ids.iter().copied().enumerate().map(|(i, v)| (v, i as u32)).collect();
    let source: Vec<_> = ids.iter().map(at).collect();
    let mut repeated = Vec::with_capacity(source.len() * copies);
    if repeats == 0 {
        repeated.extend_from_slice(&source);
    }
    for copy in 0..repeats {
        let step = direction.map(|v| width * v);
        let offset = step.map(|v| v * (copy as f32));
        let origin: [f32; 3] = std::array::from_fn(|i| export_center[i] + offset[i]);
        for p in &source {
            repeated.push(std::array::from_fn(|i| (p[i] - export_center[i]) + origin[i]));
        }
    }
    let (mut frames, points, limit) = source_frames(&repeated, anchor, direction, width)?;
    transform_frames(&mut frames, &guides, limit)?;
    let mut positions = apply_frames(&frames, &points);
    let mut faces = Vec::new();
    let mut face_uvs = Vec::new();
    let mut face_groups = Vec::new();
    let mut sources: Vec<_> =
        source_faces.iter().cycle().take(source_faces.len() * copies).map(|&f| Some(f)).collect();
    for copy in 0..copies {
        for &(part, f) in &source_faces {
            let index = parts[part].0;
            let g = &geometry[index];
            let (face, material) = &g.faces[f];
            faces.push((
                face.iter()
                    .map(|&v| source_map[&(index, v)] + (copy * source.len()) as u32)
                    .collect::<Vec<_>>(),
                *material,
            ));
            face_uvs.push(g.face_uvs[f].clone());
            face_groups.push(part);
        }
    }
    let groups = &(0..parts.len()).collect::<Vec<_>>();
    let mut stored = None;
    let mut welded: Vec<_> = (0..positions.len() as u32).collect();
    if modifier.mode == ReadMode::Collision {
        let points = positions.len();
        let mut mesh = Mesh::new(positions, faces, face_uvs, face_groups, |ends| {
            let ends = ends.map(|v| ids[v as usize % ids.len()]);
            !slots.unknown && slots.reversed(ends[0].0, ends.map(|(_, v)| v))
        });
        mesh.slots = if slots.unknown {
            (0..points as u32).collect()
        } else if repeats == 0 {
            slots.kept(&ids)
        } else {
            let removed: Vec<_> = source_faces.iter().map(|&(part, f)| (parts[part].0, f)).collect();
            slots.replace(geometry, &removed, points)
        };
        for group in cleaned_groups(geometry, &parts) {
            if clean_group(&mut mesh, group).is_err() {
                // Coplanar overlaps can remain after insertion. Retry the original
                // geometry with unique groups, as in the compiler. The speculative
                // cleanup has already consumed the old vertex slots.
                slots.unknown = true;
                let compiled = Deformation { mode: ReadMode::Compile, ..modifier.clone() };
                return apply_compiled(geometry, selected.to_vec(), &compiled);
            }
        }
        ensure!(
            !(slots.unknown && mesh.split),
            "crystal deformation vertex on edge after a modifier with unknown vertex order"
        );
        ensure!(!mesh.polygon, "crystal deformation rebuilds a face with more than four corners");
        match mesh.untouched() {
            Some(_) if repeats == 0 => {}
            Some(edges) if !slots.unknown => stored = Some((mesh.slots.clone(), edges)),
            _ => slots.unknown = true,
        }
        for v in &mut welded {
            *v = mesh.survivor(*v);
        }
        // Rebuilt faces come after the sources and have none.
        sources.resize(mesh.faces.len(), None);
        discard_marked(&mut sources, &mesh.removed);
        (positions, faces, face_uvs, face_groups) = mesh.finish();
        // Every inserted vertex is welded into the source vertex it copies.
        ensure!(
            faces.iter().flat_map(|(face, _)| face).all(|&v| (v as usize) < points),
            "crystal deformation kept an inserted vertex"
        );
        positions.truncate(points);
    } else {
        let internal = internal_faces(&positions, &faces, &face_groups, groups);
        discard_marked(&mut faces, &internal);
        discard_marked(&mut face_uvs, &internal);
        discard_marked(&mut face_groups, &internal);
        discard_marked(&mut sources, &internal);
        welded = weld_groups(&positions, &mut faces, &face_groups, groups);
        let paired = vec![false; faces.len()];
        let internal = tiled_caps(&positions, &faces, &face_groups, groups, &paired);
        discard_marked(&mut faces, &internal);
        discard_marked(&mut face_uvs, &internal);
        discard_marked(&mut face_groups, &internal);
        discard_marked(&mut sources, &internal);
        let paired = vec![false; faces.len()];
        check_coplanar(&positions, &faces, &face_groups, groups, &paired)?;
        check_edges(&positions, &faces, &face_groups, groups)?;
    }
    if repeats == 0 {
        move_faces(
            geometry,
            &parts,
            &ids,
            &positions,
            &welded,
            &source_faces,
            faces,
            face_uvs,
            face_groups,
            &sources,
        );
        return Ok(());
    }
    let local = replace_faces(geometry, &parts, &ids, positions, faces, face_uvs, face_groups);
    if let Some((added, edges)) = stored {
        slots.append(geometry, &ids, &local, &added, &edges);
    }
    Ok(())
}

// The collision loader looks for a common ancestor above the first group. If it
// owns every face, only the faces directly in that ancestor are cleaned.
fn cleaned_groups(geometry: &[Geometry], parts: &[(usize, usize)]) -> std::ops::Range<usize> {
    let (index, first) = parts[0];
    let g = &geometry[index];
    let mut group = first;
    for _ in 0..g.group_parents.len() {
        let Some(&parent) = g.group_parents.get(group).filter(|&&p| p != u32::MAX) else { break };
        group = parent as usize;
        if parts.iter().all(|&(i, part)| i == index && in_group(&g.group_parents, part, group)) {
            let part = parts.iter().position(|&part| part == (index, group));
            return part.map_or(0..0, |part| part..part + 1);
        }
    }
    0..parts.len()
}

fn weld_groups(
    positions: &[[f32; 3]],
    faces: &mut [(Vec<u32>, i32)],
    face_groups: &[usize],
    groups: &[usize],
) -> Vec<u32> {
    let mut remap: Vec<_> = (0..positions.len() as u32).collect();
    for &group in groups {
        // Keep first occurrence order because it determines which vertex survives welding.
        let mut seen = std::collections::HashSet::new();
        let mut points: Vec<_> = faces
            .iter()
            .zip(face_groups)
            .rev()
            .filter(|(_, fg)| **fg == group)
            .flat_map(|((face, _), _)| face.iter().copied())
            .filter(|&v| seen.insert(v))
            .map(|v| v as usize)
            .take(3000)
            .collect();
        if points.len() >= 3000 {
            continue;
        }
        let mut i = 0;
        while i < points.len() {
            let mut j = i + 1;
            while j < points.len() {
                let d = difference(positions[points[i]], positions[points[j]]);
                if (d[1] * d[1] + d[0] * d[0]) + d[2] * d[2] < EPS {
                    // The compiler records one remap in each selected group.
                    // Runtime collision uses this helper only on a copy of a single cap group.
                    remap[points[j]] = points[i] as u32;
                    points.swap_remove(j);
                } else {
                    j += 1;
                }
            }
            i += 1;
        }
    }
    for (face, _) in faces {
        for v in face {
            *v = remap[*v as usize];
        }
    }
    remap
}

// Faces keep their age, except the ones that the cleanup rebuilt. Unselected
// faces follow the vertices that they share.
#[allow(clippy::too_many_arguments)]
fn move_faces(
    geometry: &mut [Geometry],
    parts: &[(usize, usize)],
    ids: &[(usize, u32)],
    positions: &[[f32; 3]],
    welded: &[u32],
    source_faces: &[(usize, usize)],
    faces: Vec<(Vec<u32>, i32)>,
    face_uvs: Vec<Vec<[f32; 2]>>,
    face_groups: Vec<usize>,
    sources: &[Option<(usize, usize)>],
) {
    let age = next_age(geometry);
    let mut moved = std::collections::HashMap::new();
    for ((&(index, v), &p), &to) in ids.iter().zip(positions).zip(welded) {
        geometry[index].positions[v as usize] = p;
        moved.insert((index, v), ids[to as usize].1);
    }
    let mut removed: std::collections::HashSet<_> =
        source_faces.iter().map(|&(part, f)| (parts[part].0, f)).collect();
    for (index, g) in geometry.iter_mut().enumerate() {
        for (f, (face, _)) in g.faces.iter_mut().enumerate() {
            if !removed.contains(&(index, f)) {
                let mut changed = false;
                for v in face.iter_mut() {
                    if let Some(&to) = moved.get(&(index, *v)) {
                        *v = to;
                        changed = true;
                    }
                }
                if changed {
                    g.normals[f] = face_normal(&g.positions, face);
                }
            }
        }
    }
    for (i, (((face, material), uv), part)) in faces.into_iter().zip(face_uvs).zip(face_groups).enumerate() {
        let (index, group) = parts[part];
        let g = &mut geometry[index];
        let face: Vec<_> = face.into_iter().map(|v| ids[v as usize].1).collect();
        let normal = face_normal(&g.positions, &face);
        if let Some((_, f)) = sources[i] {
            removed.remove(&(index, f));
            g.faces[f].0 = face;
            g.normals[f] = normal;
        } else {
            g.faces.push((face, material));
            g.normals.push(normal);
            g.face_groups.push(group);
            g.face_uvs.push(uv);
            g.ages.push((age, i as u32));
        }
    }
    for (i, g) in geometry.iter_mut().enumerate() {
        g.remove_faces(&removed.iter().filter(|r| r.0 == i).map(|r| r.1).collect::<Vec<_>>());
    }
}

fn replace_faces(
    geometry: &mut [Geometry],
    parts: &[(usize, usize)],
    ids: &[(usize, u32)],
    positions: Vec<[f32; 3]>,
    faces: Vec<(Vec<u32>, i32)>,
    face_uvs: Vec<Vec<[f32; 2]>>,
    face_groups: Vec<usize>,
) -> Vec<u32> {
    let age = next_age(geometry);
    let mut involved = Vec::new();
    for &(i, _) in parts {
        if !involved.contains(&i) {
            involved.push(i);
        }
    }
    for &i in &involved {
        let g = &mut geometry[i];
        let removed: Vec<_> = g
            .face_groups
            .iter()
            .enumerate()
            .filter_map(|(f, &group)| {
                parts
                    .iter()
                    .any(|&(index, root)| index == i && in_group(&g.group_parents, group, root))
                    .then_some(f)
            })
            .collect();
        g.remove_faces(&removed);
        if g.faces.is_empty() {
            g.positions.clear();
            g.edges.clear();
        } else {
            let remaining: std::collections::HashSet<_> =
                g.faces.iter().flat_map(|(face, _)| sides(face)).collect();
            g.edges.retain(|&[a, b]| remaining.contains(&(a, b)) || remaining.contains(&(b, a)));
        }
    }
    let mut local = Vec::with_capacity(positions.len());
    for (position, &(index, _)) in positions.into_iter().zip(ids.iter().cycle()) {
        let g = &mut geometry[index];
        local.push(g.positions.len() as u32);
        g.positions.push(position);
    }
    for (f, (((mut face, material), uv), part)) in
        faces.into_iter().zip(face_uvs).zip(face_groups).enumerate()
    {
        let (index, group) = parts[part];
        let g = &mut geometry[index];
        for v in &mut face {
            *v = local[*v as usize];
        }
        g.normals.push(face_normal(&g.positions, &face));
        g.faces.push((face, material));
        g.face_groups.push(group);
        g.face_uvs.push(uv);
        g.ages.push((age, f as u32));
    }
    local
}

pub(crate) fn face_normal(positions: &[[f32; 3]], face: &[u32]) -> [f32; 3] {
    let mut normal = [0.0; 3];
    let Some(&first) = face.first() else { return normal };
    let origin = positions[first as usize];
    for pair in face[1..].windows(2) {
        let a = difference(positions[pair[0] as usize], origin);
        let b = difference(positions[pair[1] as usize], origin);
        let n = cross(a, b);
        for i in 0..3 {
            normal[i] += n[i];
        }
    }
    normalize(normal, false)
}

pub(crate) fn on_edge(p: [f32; 3], a: [f32; 3], b: [f32; 3]) -> bool {
    let d = difference(b, a);
    let len = length(d);
    let inv = 1.0 / len;
    let v = difference(p, a);
    let projection = ((inv * d[1]) * v[1] + (inv * d[0]) * v[0]) + (inv * d[2]) * v[2];
    projection >= -EPS && projection <= len + EPS && (length(v) - projection).abs() <= EPS
}

fn same_direction(a: [f32; 3], b: [f32; 3]) -> bool {
    let c = cross(a, b);
    (a[1] * b[1] + a[0] * b[0]) + a[2] * b[2] > 0.0 && (c[1] * c[1] + c[0] * c[0]) + c[2] * c[2] < 0.001
}

// A bent or empty quad does not collect its neighbors.
fn collects_neighbors(positions: &[[f32; 3]], face: &[u32]) -> bool {
    let &[a, b, c, d] = face else { return true };
    let edge = |v: u32| difference(positions[v as usize], positions[a as usize]);
    let (n, d) = (cross(edge(b), edge(c)), edge(d));
    (n[0] * n[0] + n[1] * n[1]) + n[2] * n[2] >= TINY && (n[0] * d[0] + n[1] * d[1]) + n[2] * d[2] <= EPS
}

// Group connected faces with nearly the same direction. The first face of a
// component later selects the plane to clean, so keep the loader's order: start
// from the oldest face left and fill each gap in the list with its last face.
fn cap_components(
    positions: &[[f32; 3]],
    faces: &[(Vec<u32>, i32)],
    part: &[usize],
    normals: &[[f32; 3]],
) -> Vec<Vec<usize>> {
    let mut users = std::collections::HashMap::<_, Vec<usize>>::new();
    for (i, &f) in part.iter().enumerate() {
        for &v in &faces[f].0 {
            users.entry(v).or_default().push(i);
        }
    }
    let mut left: Vec<_> = (0..part.len()).rev().collect();
    let mut components = Vec::new();
    while let Some(start) = left.pop() {
        let mut found = vec![start];
        let mut pending = Vec::new();
        if collects_neighbors(positions, &faces[part[start]].0) {
            pending.push(start);
        }
        while let Some(i) = pending.pop() {
            for j in faces[part[i]].0.iter().flat_map(|v| &users[v]).copied() {
                if !found.contains(&j) && same_direction(normals[i], normals[j]) {
                    found.push(j);
                    pending.push(j);
                }
            }
        }
        let mut component = vec![start];
        for &j in &found[1..] {
            if let Some(at) = left.iter().position(|&i| i == j) {
                left.swap_remove(at);
                component.push(j);
            }
        }
        components.push(component);
    }
    components
}

// Each component only looks for opposites on the plane of its first face. All
// coincident copies there are removed, while the next tiles of a curved cap can
// stay. A component whose first face is already gone is skipped.
fn opposite_caps(
    positions: &[[f32; 3]],
    faces: &[(Vec<u32>, i32)],
    part: &[usize],
    normals: &[[f32; 3]],
    component: &[usize],
    internal: &[bool],
) -> Option<Vec<usize>> {
    let seed = component[0];
    let n = normals[seed];
    if internal[part[seed]] || (n[0] * n[0] + n[1] * n[1]) + n[2] * n[2] <= TINY {
        return None;
    }
    let distance = |i: usize| {
        let p = positions[faces[part[i]].0[0] as usize];
        (n[1] * p[1] + n[0] * p[0]) + n[2] * p[2]
    };
    let mut removed = Vec::new();
    for (j, &f) in part.iter().enumerate() {
        if internal[f]
            || !(0..3).all(|k| near(n[k], -normals[j][k]))
            || (distance(j) - distance(seed)).abs() > EPS
        {
            continue;
        }
        let matched = removed.len();
        removed.extend(
            component
                .iter()
                .map(|&i| part[i])
                .filter(|&i| !internal[i] && opposite_corners(&faces[i].0, &faces[f].0, positions)),
        );
        if removed.len() > matched {
            removed.push(f);
        }
    }
    Some(removed)
}

// Follow the collision loader's order for one group: weld and insert vertices
// within each connected cap and drop its opposites, then insert and weld across
// the whole group. The size limits count the group before any change.
fn clean_group(mesh: &mut Mesh, group: usize) -> Result<()> {
    let faces = |mesh: &Mesh| -> Vec<_> {
        (0..mesh.faces.len()).filter(|&f| mesh.groups[f] == group && !mesh.removed[f]).collect()
    };
    let part = faces(mesh);
    let (vertices, mut edges) = mesh.parts(part.iter().rev().copied());
    let (points, sides) = (vertices.len(), edges.len());
    if part.len() < 500 {
        let normals: Vec<_> = part.iter().map(|&f| face_normal(&mesh.positions, &mesh.faces[f].0)).collect();
        for component in cap_components(&mesh.positions, &mesh.faces, &part, &normals) {
            let Some(opposites) =
                opposite_caps(&mesh.positions, &mesh.faces, &part, &normals, &component, &mesh.removed)
            else {
                continue;
            };
            let (vertices, mut edges) = mesh.parts(component.iter().map(|&i| part[i]));
            mesh.weld(&vertices);
            mesh.insert(&vertices, &mut edges);
            mesh.discard(&opposites);
        }
        // The loader compares whole caps by position. Weld a copy to find the
        // ones that it would remove or cut, before any edge is split.
        let part = faces(mesh);
        let mut caps: Vec<_> = part.iter().map(|&f| mesh.faces[f].clone()).collect();
        let owners = vec![group; caps.len()];
        let mut paired = opposite_faces(&mesh.positions, &caps);
        weld_groups(&mesh.positions, &mut caps, &owners, &[group]);
        let tiled = tiled_caps(&mesh.positions, &caps, &owners, &[group], &paired);
        mesh.discard(&part.iter().zip(&tiled).filter(|(_, t)| **t).map(|(&f, _)| f).collect::<Vec<_>>());
        discard_marked(&mut caps, &tiled);
        discard_marked(&mut paired, &tiled);
        check_coplanar(&mesh.positions, &caps, &vec![group; caps.len()], &[group], &paired)?;
    }
    if points < 1000 && sides < 1000 {
        // The second pass also visits the edges that the first one made.
        mesh.insert(&vertices, &mut edges);
        mesh.insert(&vertices, &mut edges);
    }
    if points < 3000 {
        mesh.weld(&vertices);
    }
    Ok(())
}

// Opposite faces that the loader kept because they are off the seed plane.
fn opposite_faces(positions: &[[f32; 3]], faces: &[(Vec<u32>, i32)]) -> Vec<bool> {
    let normals: Vec<_> = faces.iter().map(|(f, _)| face_normal(positions, f)).collect();
    let opposite = |i: usize, j: usize| {
        (0..3).all(|k| near(normals[i][k], -normals[j][k]))
            && opposite_corners(&faces[i].0, &faces[j].0, positions)
    };
    (0..faces.len()).map(|i| (0..faces.len()).any(|j| opposite(i, j))).collect()
}

fn opposite_corners(a: &[u32], b: &[u32], positions: &[[f32; 3]]) -> bool {
    a.len() == b.len()
        && (0..b.len()).any(|start| {
            a.iter().enumerate().all(|(corner, &v)| {
                let other = b[(start + b.len() - corner) % b.len()];
                (0..3).all(|k| near(positions[v as usize][k], positions[other as usize][k]))
            })
        })
}

fn internal_faces(
    positions: &[[f32; 3]],
    faces: &[(Vec<u32>, i32)],
    face_groups: &[usize],
    groups: &[usize],
) -> Vec<bool> {
    let mut internal = vec![false; faces.len()];
    for &group in groups {
        let part: Vec<_> = (0..faces.len()).filter(|&i| face_groups[i] == group).collect();
        if part.len() >= 500 {
            continue;
        }
        let normals: Vec<_> = part.iter().map(|&i| face_normal(positions, &faces[i].0)).collect();
        for (index, &i) in part.iter().enumerate() {
            let a = &faces[i].0;
            if internal[i] || a.len() < 3 {
                continue;
            }
            for (other, &j) in part[..index].iter().enumerate() {
                let b = &faces[j].0;
                if internal[j]
                    || a.len() != b.len()
                    || !(0..3).all(|k| near(normals[index][k], -normals[other][k]))
                {
                    continue;
                }
                if opposite_corners(a, b, positions) {
                    internal[i] = true;
                    internal[j] = true;
                    break;
                }
            }
        }
    }
    internal
}

fn sides(face: &[u32]) -> impl Iterator<Item = (u32, u32)> + '_ {
    face.iter().copied().zip(face.iter().copied().cycle().skip(1))
}

fn tiled_caps(
    positions: &[[f32; 3]],
    faces: &[(Vec<u32>, i32)],
    face_groups: &[usize],
    groups: &[usize],
    paired: &[bool],
) -> Vec<bool> {
    let mut internal = vec![false; faces.len()];
    for &group in groups {
        let part: Vec<_> = (0..faces.len()).filter(|&i| face_groups[i] == group).collect();
        if part.len() >= 500 {
            continue;
        }
        let mut neighbors = std::collections::HashMap::<_, Vec<usize>>::new();
        let normals: Vec<_> = part
            .iter()
            .enumerate()
            .map(|(index, &i)| {
                for edge in sides(&faces[i].0) {
                    neighbors.entry(edge).or_default().push(index);
                }
                face_normal(positions, &faces[i].0)
            })
            .collect();
        for (&i, &n) in part.iter().zip(&normals) {
            if internal[i] || paired[i] || length(n) <= TINY {
                continue;
            }
            let origin = positions[faces[i].0[0] as usize];
            let mut boundary: Vec<_> = sides(&faces[i].0).collect();
            let mut matched = vec![i];
            while let Some(&(a, b)) = boundary.last() {
                let Some(adjacent) = neighbors.get(&(b, a)) else { break };
                let Some(j) = adjacent.iter().find_map(|&index| {
                    let j = part[index];
                    (!internal[j]
                        && !paired[j]
                        && !matched.contains(&j)
                        && (0..3).all(|k| near(n[k], -normals[index][k]))
                        && faces[j].0.iter().all(|&v| {
                            let d = difference(positions[v as usize], origin);
                            (n[1] * d[1] + n[0] * d[0] + n[2] * d[2]).abs() <= EPS
                        }))
                    .then_some(j)
                }) else {
                    break;
                };
                matched.push(j);
                for (v, w) in sides(&faces[j].0) {
                    if let Some(at) = boundary.iter().position(|&edge| edge == (w, v)) {
                        boundary.swap_remove(at);
                    } else {
                        boundary.push((v, w));
                    }
                }
            }
            if boundary.is_empty() {
                for j in matched {
                    internal[j] = true;
                }
            }
        }
    }
    internal
}

// Use the same diagonal as the collision mesh. A shared edge alone has no area.
fn overlaps(positions: &[[f32; 3]], a: &[u32], b: &[u32], normal: [f32; 3]) -> Result<bool> {
    let triangles = |face: &[u32], tri: &[usize; 3]| tri.map(|i| positions[face[i] as usize]);
    let left = face_triangles(a.len())?;
    let right = face_triangles(b.len())?;
    Ok(left.iter().any(|i| {
        right.iter().any(|j| {
            let a = triangles(a, i);
            let b = triangles(b, j);
            !separated(a, b, normal) && !separated(b, a, normal)
        })
    }))
}

fn separated(a: [[f32; 3]; 3], b: [[f32; 3]; 3], normal: [f32; 3]) -> bool {
    // The inward half-plane of each edge must contain part of the other triangle.
    (0..3).any(|i| {
        let origin = a[i];
        let axis = cross(normal, difference(a[(i + 1) % 3], origin));
        let project = |p| {
            let d = difference(p, origin);
            axis[0] * d[0] + axis[1] * d[1] + axis[2] * d[2]
        };
        let inside = project(a[(i + 2) % 3]).signum();
        let tolerance = EPS * length(axis);
        b.iter().all(|&p| inside * project(p) <= tolerance)
    })
}

fn check_coplanar(
    positions: &[[f32; 3]],
    faces: &[(Vec<u32>, i32)],
    face_groups: &[usize],
    groups: &[usize],
    paired: &[bool],
) -> Result<()> {
    for &group in groups {
        let part: Vec<_> = faces
            .iter()
            .zip(face_groups)
            .enumerate()
            .filter(|(_, (_, g))| **g == group)
            .map(|(i, (f, _))| (&f.0, paired[i]))
            .collect();
        if part.len() < 500 {
            let normals: Vec<_> = part.iter().map(|(f, _)| face_normal(positions, f)).collect();
            for (i, &(a, keep_a)) in part.iter().enumerate() {
                let n = normals[i];
                if n[0] * n[0] + n[1] * n[1] + n[2] * n[2] <= TINY {
                    continue;
                }
                let p = positions[a[0] as usize];
                let plane = (n[1] * p[1] + n[0] * p[0]) + n[2] * p[2];
                for (j, &(b, keep_b)) in part[..i].iter().enumerate() {
                    if !(0..3).all(|k| near(n[k], -normals[j][k])) {
                        continue;
                    }
                    let p = positions[b[0] as usize];
                    if !(keep_a && keep_b && opposite_corners(a, b, positions))
                        && (((n[1] * p[1] + n[0] * p[0]) + n[2] * p[2]) - plane).abs() <= EPS
                        && overlaps(positions, a, b, n)?
                    {
                        bail!("unsupported coplanar crystal deformation faces {i} and {j} in group {group}");
                    }
                }
            }
        }
    }
    Ok(())
}

// The compiler's rebuild of these edges is not known. The collision loader
// splits them in `Mesh::insert`.
fn check_edges(
    positions: &[[f32; 3]],
    faces: &[(Vec<u32>, i32)],
    face_groups: &[usize],
    groups: &[usize],
) -> Result<()> {
    'groups: for &group in groups {
        let mut points = std::collections::BTreeSet::new();
        let mut edges = std::collections::BTreeSet::new();
        for ((face, _), _) in faces.iter().zip(face_groups).filter(|(_, g)| **g == group) {
            for (&a, &b) in face.iter().zip(face.iter().cycle().skip(1)) {
                points.insert(a);
                edges.insert((a.min(b), a.max(b)));
            }
            if points.len() >= 1000 {
                continue 'groups;
            }
        }
        for v in points {
            let p = positions[v as usize];
            for &(a, b) in &edges {
                if v == a || v == b {
                    continue;
                }
                let start = positions[a as usize];
                let end = positions[b as usize];
                if (0..3).all(|i| near(p[i], start[i])) || (0..3).all(|i| near(p[i], end[i])) {
                    continue;
                }
                if on_edge(p, start, end) {
                    bail!("unsupported crystal deformation vertex {v} on edge {a}-{b} in group {group}");
                }
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn strip(x: f32) -> Geometry {
        let positions = vec![[x, 0., 0.], [x, 0.4, 0.], [0., 0.4, 1.], [0., 0., 1.]];
        let face = vec![0, 1, 2, 3];
        Geometry {
            normals: vec![face_normal(&positions, &face)],
            positions,
            faces: vec![(face, 7)],
            face_uvs: vec![vec![[0., 0.], [0., 1.], [1., 1.], [1., 0.]]],
            face_groups: vec![0],
            group_parents: vec![u32::MAX],
            edges: Vec::new(),
            ages: vec![(0, 0)],
        }
    }

    fn mesh(positions: &[[f32; 3]], faces: &[(Vec<u32>, i32)], groups: &[usize]) -> Mesh {
        let uvs = faces.iter().map(|(face, _)| vec![[0.; 2]; face.len()]).collect();
        let mut mesh = Mesh::new(positions.to_vec(), faces.to_vec(), uvs, groups.to_vec(), |_| false);
        mesh.slots = (0..positions.len() as u32).collect();
        mesh
    }

    fn straight(x: f32, length: f32) -> Deformation {
        let transform = [1., 0., 0., 0., 1., 0., 0., 0., 1., x, 0.2, 0.];
        let mut guide = transform;
        guide[11] = length;
        Deformation {
            mode: ReadMode::Compile,
            center: [x, 0.2, 0.5],
            half: [x, 0.2, 0.5],
            transform,
            guides: vec![guide],
        }
    }

    fn add_face(g: &mut Geometry, group: usize, face: Vec<u32>, material: i32) {
        g.normals.push(face_normal(&g.positions, &face));
        g.face_uvs.push(vec![[0.; 2]; face.len()]);
        g.ages.push((0, g.faces.len() as u32));
        g.faces.push((face, material));
        g.face_groups.push(group);
    }

    // The final weld moves the last vertex into each gap, so after welding 3 into
    // 0 it would keep 8 instead of 4. Edge ends are welded in list order first.
    #[test]
    fn edge_ends_are_welded_in_list_order_before_the_final_weld() {
        let mut g = Geometry {
            positions: vec![
                [0., 0., 0.],
                [-1., 0., 1.],
                [-1., 1., 1.],
                [0., 2e-6, 0.],
                [2., 0., 0.],
                [1., 1., 0.],
                [3., 0., 1.],
                [3., 1., 1.],
                [2., 2e-6, 0.],
            ],
            ..strip(0.)
        };
        g.faces = [[0, 1, 2], [3, 4, 5], [6, 7, 8]].map(|f| (f.to_vec(), 0)).to_vec();
        g.face_uvs = vec![vec![[0.; 2]; 3]; 3];
        g.face_groups = vec![0; 3];
        g.normals = g.faces.iter().map(|(f, _)| face_normal(&g.positions, f)).collect();
        g.ages = vec![(0, 0), (0, 1), (0, 2)];
        let modifier = Deformation {
            mode: ReadMode::Collision,
            center: [1., 0.5, 0.5],
            half: [2., 0.5, 0.5],
            ..straight(1., 1.)
        };
        apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
        let faces: Vec<_> = g.faces.iter().map(|(f, _)| f.clone()).collect();
        // Collision output numbers source vertices in descending order.
        assert_eq!(faces, [[2, 1, 4], [8, 4, 3], [8, 7, 6]]);
    }

    #[test]
    fn nested_groups_keep_child_corners_when_only_the_parent_is_cleaned() {
        let mut g = strip(0.);
        g.positions.push([0., 2e-6, 0.]);
        g.group_parents = vec![u32::MAX, 0];
        // Both selections visit the child, but only the parent face participates
        // in the weld. A child corner must not replace the parent corner.
        for first in [4, 0] {
            add_face(&mut g, 1, vec![first, 1, 2, 3], 7);
        }
        let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 1.) };
        apply(std::slice::from_mut(&mut g), &[(0, 0), (0, 1)], &modifier, &mut Slots::default()).unwrap();
        assert_eq!(g.faces.iter().map(|f| f.0[0]).collect::<Vec<_>>(), [4, 0, 4, 4, 0]);
    }

    #[test]
    fn compiler_keeps_one_remap_for_vertices_shared_between_groups() {
        let mut g = strip(0.);
        g.positions.push([0., 2e-6, 0.]);
        g.group_parents.push(u32::MAX);
        // The groups encounter the same seam in opposite orders.
        for (first, group) in [(4, 0), (4, 1), (0, 1)] {
            g.faces.push((vec![first, 1, 2, 3], 7));
            g.face_groups.push(group);
            g.face_uvs.push(g.face_uvs[0].clone());
            g.normals.push(g.normals[0]);
            g.ages.push((0, g.ages.len() as u32));
        }
        apply(std::slice::from_mut(&mut g), &[(0, 0), (0, 1)], &straight(0., 1.), &mut Slots::default())
            .unwrap();
        assert_eq!(g.faces.iter().map(|f| f.0[0]).collect::<Vec<_>>(), [4, 0, 0, 4]);
    }

    #[test]
    fn repeated_seams_are_welded_before_edge_checks() {
        let mut g = strip(0.0015);
        let uvs = g.face_uvs[0].clone();
        apply(std::slice::from_mut(&mut g), &[(0, 0)], &straight(0.00075, 2.), &mut Slots::default())
            .unwrap();
        assert_eq!(g.faces.len(), 2);
        assert_eq!(g.faces[0].0[2], g.faces[1].0[1]);
        assert_eq!(g.faces[0].0[3], g.faces[1].0[0]);
        assert_eq!(g.face_uvs, [uvs.clone(), uvs]);
        assert_eq!(g.positions[g.faces[0].0[0] as usize][2], 0.);
        assert_eq!(g.positions[g.faces[1].0[2] as usize][2], 2.);
    }

    #[test]
    fn tied_planes_follow_compiler_and_collision_vertex_order() {
        for (lower, higher) in [(1. - 8e-6, 1.), (1., 1. - 8e-6)] {
            for (mode, expected) in [(ReadMode::Compile, lower), (ReadMode::Collision, higher)] {
                let mut g = strip(0.);
                g.positions[2][2] = lower;
                g.positions[3][2] = higher;
                let modifier = Deformation { mode, ..straight(0., 2.) };
                apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
                let seam: Vec<_> =
                    g.positions.iter().map(|p| p[2]).filter(|z| (z - 1.).abs() < 0.1).collect();
                assert_eq!(seam.len(), 4);
                assert!(seam.iter().all(|z| (z - expected).abs() < 2e-6), "{expected} {seam:?}");
            }
        }
    }

    #[test]
    fn empty_collision_parents_preserve_child_seams_across_modifiers() {
        let mut g = strip(0.);
        g.group_parents = vec![u32::MAX, 0, 1, 1];
        g.face_groups = vec![2, 3];
        // A separate strip starts within weld distance of the first one.
        g.positions.push([0., 0.000061, 0.]);
        g.faces.push((vec![4, 1, 2, 3], 9));
        g.face_uvs.push(g.face_uvs[0].clone());
        g.normals.push(g.normals[0]);
        g.ages.push((0, 1));
        let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 1.) };
        let selected = [(0, 0), (0, 1), (0, 2), (0, 3)];
        for count in [3, 9] {
            apply(std::slice::from_mut(&mut g), &selected, &modifier, &mut Slots::default()).unwrap();
            for (group, material) in [(2, 7), (3, 9)] {
                assert_eq!(g.face_groups.iter().filter(|&&v| v == group).count(), count);
                assert_eq!(g.faces.iter().filter(|f| f.1 == material).count(), count);
            }
            assert_ne!(g.faces[0].0[0], g.faces[1].0[0]);
        }
    }

    // The server removes a cap pair from a root group, but keeps it in a group
    // whose parent contains every deformed face.
    #[test]
    fn caps_below_a_common_parent_are_kept() {
        for (parent, kept) in [(u32::MAX, 0), (0, 4)] {
            let mut g = strip(0.);
            g.group_parents = vec![u32::MAX, parent];
            g.face_groups = vec![1, 1];
            g.faces.push((vec![3, 2, 1, 0], 7));
            g.face_uvs.push(g.face_uvs[0].clone());
            g.normals.push(g.normals[0].map(|x| -x));
            g.ages.push((0, 1));
            let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 1.) };
            let refs = if parent == 0 { [(0, 0), (0, 1)] } else { [(0, 1), (0, 1)] };
            apply(std::slice::from_mut(&mut g), &refs, &modifier, &mut Slots::default()).unwrap();
            assert_eq!(g.faces.len(), kept);
        }
    }

    #[test]
    fn only_the_common_parent_of_nested_groups_is_cleaned() {
        // The dedicated server keeps both nearly coincident corners, because
        // the one face directly in the parent has nothing to weld. Without a
        // common parent it cleans every group and one corner survives.
        for (parent, corners) in [(0, vec![0, 4, 4, 0, 4, 4, 0, 0, 4]), (u32::MAX, vec![0; 9])] {
            let mut g = strip(0.);
            g.positions.push([0., 0.000061, 0.]);
            g.group_parents = vec![u32::MAX, parent, parent];
            for (first, group) in [(4, 1), (0, 1), (0, 2), (4, 2)] {
                g.faces.push((vec![first, 1, 2, 3], 7));
                g.face_groups.push(group);
                g.face_uvs.push(g.face_uvs[0].clone());
                g.normals.push(g.normals[0]);
                g.ages.push((0, g.ages.len() as u32));
            }
            let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 1.) };
            let refs: &[_] = if parent == 0 {
                &[(0, 0), (0, 1), (0, 2)]
            } else {
                &[(0, 2), (0, 1), (0, 0), (0, 1), (0, 2)]
            };
            apply(std::slice::from_mut(&mut g), refs, &modifier, &mut Slots::default()).unwrap();
            assert_eq!(g.faces.iter().map(|f| f.0[0]).collect::<Vec<_>>(), corners);
        }
    }

    #[test]
    fn runtime_deformation_visits_nested_faces_newest_first_per_reference() {
        let mut g = strip(0.);
        g.group_parents = vec![u32::MAX, 0, 1];
        g.face_groups = vec![1, 2];
        g.faces.push((g.faces[0].0.clone(), 9));
        g.face_uvs.push(g.face_uvs[0].clone());
        g.normals.push(g.normals[0]);
        g.ages.push((0, 1));
        let layers = [(Some("road".into()), vec![1, 2, 3], false, 0)];
        let refs = [(1, Some("road".into())), (3, Some("road".into()))];
        let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 1.) };
        apply_layers(std::slice::from_mut(&mut g), &layers, &refs, &modifier, false, &mut Slots::default())
            .unwrap();
        assert_eq!(g.faces.iter().map(|f| f.1).collect::<Vec<_>>(), [9, 7, 9]);
    }

    // A curved magnet road cap and its opposite, with the faces that the
    // dedicated server left for one, two and three visits of their group.
    #[test]
    fn repeated_visits_clean_curved_caps_as_one_group() {
        let positions = [
            [10.6, 0.676, 20.964],
            [10.783, 0.68, 20.414],
            [10.248, 0.56, 20.756],
            [10.364, 0.561, 20.408],
            [10.325, 0.52, 20.577],
            [10.578, 0.722, 20.97],
            [10.761, 0.726, 20.419],
            [10.267, 0.52, 20.752],
            [10.306, 0.56, 20.582],
            [10.383, 0.52, 20.403],
        ];
        let caps = [
            [7, 2, 5],
            [5, 0, 7],
            [9, 1, 6],
            [6, 3, 9],
            [8, 2, 7],
            [7, 4, 8],
            [8, 4, 9],
            [9, 3, 8],
            [7, 0, 5],
            [5, 2, 7],
            [9, 3, 6],
            [6, 1, 9],
            [7, 2, 8],
            [8, 4, 7],
            [8, 3, 9],
            [9, 4, 8],
        ];
        for (visits, expected) in
            [(1, &[5, 6, 7, 13, 14, 15][..]), (2, &[5, 6, 7, 13, 14, 15]), (3, &[4, 5, 12, 13])]
        {
            let faces: Vec<_> = (0..visits).flat_map(|_| caps.iter().map(|f| (f.to_vec(), 0))).collect();
            let clean = |owner: &dyn Fn(usize) -> usize| {
                let owners: Vec<_> = (0..faces.len()).map(owner).collect();
                let groups: Vec<_> = (0..visits).collect();
                let mut mesh = mesh(&positions, &faces, &owners);
                groups.iter().for_each(|&group| clean_group(&mut mesh, group).unwrap());
                (0..faces.len()).filter(|&i| !mesh.removed[i]).collect::<Vec<_>>()
            };
            let copies = |kept: &[usize], n| {
                (0..n).flat_map(|c| kept.iter().map(move |i| i + c * 16)).collect::<Vec<_>>()
            };
            assert_eq!(clean(&|_| 0), copies(expected, visits));
            // Separate groups with the same faces do not share their copies.
            assert_eq!(clean(&|i| i / 16), copies(&[5, 6, 7, 13, 14, 15], visits));
        }
    }

    #[test]
    fn unmatched_faces_can_precede_a_coincident_pair() {
        let mut positions = [[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [-1., 0., 0.], [0., -1., 0.]];
        let faces = [(vec![0, 2, 3], 0), (vec![0, 1, 2], 0), (vec![0, 4, 3], 0), (vec![0, 2, 1], 0)];
        // The unmatched face selects the plane. The pair only cancels on it.
        let clean = |positions: &[[f32; 3]]| {
            let mut mesh = mesh(positions, &faces, &[0; 4]);
            clean_group(&mut mesh, 0).unwrap();
            mesh.removed
        };
        assert_eq!(clean(&positions), [false, true, false, true]);
        positions[3][2] = 0.01;
        assert_eq!(clean(&positions), [false; 4]);
    }

    #[test]
    fn cap_normals_are_connected_through_shared_vertices() {
        let faces = [(vec![0, 1, 2], 0), (vec![4, 5, 6], 0), (vec![2, 3, 4], 0), (vec![7, 8, 9], 0)];
        let mut normals = [[0., 0., 1.]; 4];
        let positions = [[0.; 3]; 10];
        let seeds = |normals: &[[f32; 3]]| {
            let mut seeds = [false; 4];
            for c in cap_components(&positions, &faces, &[0, 1, 2, 3], normals) {
                seeds[c[0]] = true;
            }
            seeds
        };
        assert_eq!(seeds(&normals), [true, false, false, true]);
        normals[0] = [-0.02, 0., 0.9998];
        normals[1] = [0.02, 0., 0.9998];
        assert!(!same_direction(normals[0], normals[1]));
        assert_eq!(seeds(&normals), [true, false, false, true]);
        normals[2] = [0., 1., 0.];
        assert_eq!(seeds(&normals), [true; 4]);
        assert!(!same_direction([0., 0., 1.], [0., 0., -1.]));
        for (x, expected) in [(0.03162f32, true), (0.03163, false)] {
            assert_eq!(same_direction([0., 0., 1.], [x, 0., (1. - x * x).sqrt()]), expected);
        }
    }

    #[test]
    fn only_complete_opposite_tilings_cancel() {
        let mut positions = [[0., 0., 0.], [1., 0., 0.], [1., 1., 0.], [0., 1., 0.], [0.5, 0.5, 0.]];
        let mut faces = [
            (vec![0, 1, 2, 3], 3),
            (vec![1, 0, 4], 1),
            (vec![2, 1, 4], 1),
            (vec![3, 2, 4], 1),
            (vec![0, 3, 4], 1),
        ];
        assert_eq!(tiled_caps(&positions, &faces, &[0; 5], &[0], &[false; 5]), [true; 5]);
        assert_eq!(tiled_caps(&positions, &faces[..4], &[0; 4], &[0], &[false; 4]), [false; 4]);
        assert_eq!(tiled_caps(&positions, &faces, &[0, 0, 1, 0, 0], &[0, 1], &[false; 5]), [false; 5]);
        faces[0].0.reverse();
        assert_eq!(tiled_caps(&positions, &faces, &[0; 5], &[0], &[false; 5]), [false; 5]);
        faces[0].0.reverse();
        positions[4][2] = 0.1;
        assert_eq!(tiled_caps(&positions, &faces, &[0; 5], &[0], &[false; 5]), [false; 5]);
    }

    #[test]
    fn layers_share_the_guide_and_keep_local_indices() {
        let mut geometry = [strip(0.), strip(0.)];
        for (i, g) in geometry.iter_mut().enumerate() {
            for p in &mut g.positions {
                p[2] = (p[2] + i as f32) * 0.5;
            }
            g.faces[0].1 = i as i32;
            g.ages[0] = (i as u32, 0);
        }
        let layers = [(Some("a".into()), vec![5], false, 0), (Some("b".into()), vec![5], false, 1)];
        let refs = [(5, Some("b".into())), (5, Some("a".into()))];
        apply_layers(&mut geometry, &layers, &refs, &straight(0., 2.), false, &mut Slots::default()).unwrap();
        let [a, b] = &geometry;
        for (i, g) in geometry.iter().enumerate() {
            assert_eq!(g.faces.len(), 2);
            assert_eq!(g.positions.len(), 8);
            assert_eq!(g.faces[1].1, i as i32);
            assert_eq!(g.face_groups, [0, 0]);
        }
        assert_eq!(a.positions[0][2], 0.);
        assert_eq!(a.positions[2], b.positions[1]);
        assert_eq!(a.positions[4], b.positions[3]);
        assert_eq!(b.positions[6][2], 2.);
        assert_eq!(a.ages, [(2, 1), (2, 3)]);
        assert_eq!(b.ages, [(2, 0), (2, 2)]);
    }

    #[test]
    fn replacing_a_whole_layer_orders_its_faces_after_later_layers() {
        let mut geometry = [strip(0.), strip(0.)];
        geometry[1].ages[0] = (1, 0);
        apply(&mut geometry, &[(0, 0)], &straight(0., 2.), &mut Slots::default()).unwrap();
        assert_eq!(geometry[0].ages, [(2, 0), (2, 1)]);
        assert_eq!(geometry[1].ages, [(1, 0)]);
    }

    #[test]
    fn nested_selection_preserves_unselected_faces_sharing_an_edge() {
        let mut g = strip(0.);
        g.group_parents = vec![u32::MAX, 0, 1, u32::MAX];
        g.face_groups = vec![2, 3];
        g.positions.push([1., 0., 1.]);
        g.faces.push((vec![2, 3, 4], 5));
        g.face_uvs.push(vec![[0.5, 0.5]; 3]);
        g.normals.push(face_normal(&g.positions, &g.faces[1].0));
        g.ages.push((0, 1));
        g.edges = vec![[0, 1], [2, 3], [3, 4]];
        let original = g.clone();
        let layers = [(Some("road".into()), vec![5, 6, 7, 8], false, 0)];
        let refs = [(5, Some("road".into())), (6, Some("road".into()))];
        apply_layers(
            std::slice::from_mut(&mut g),
            &layers,
            &refs,
            &straight(0., 2.),
            false,
            &mut Slots::default(),
        )
        .unwrap();
        assert_eq!(g.group_parents, original.group_parents);
        assert_eq!(g.face_groups, [3, 2, 2]);
        assert_eq!(g.faces[0], original.faces[1]);
        assert_eq!(g.face_uvs[0], original.face_uvs[1]);
        assert_eq!(g.ages, [(0, 1), (1, 0), (1, 1)]);
        assert_eq!(g.normals[0], original.normals[1]);
        assert_eq!(g.positions[2..5], original.positions[2..5]);
        assert_eq!(g.edges, [[2, 3], [3, 4]]);
        assert_eq!(g.positions[g.faces[2].0[2] as usize][2], 2.);
    }

    #[test]
    fn unequal_guide_segments_sample_both_curves_by_distance() {
        let start =
            Frame { rotation: [1., 0., 0., 0., 1., 0., 0., 0., 1.], position: [0.; 3], parameter: 0. };
        // The first chord is 5 units and the second is 15. With parallel
        // handles each cubic passes through its chord midpoint at local t=0.5.
        let guides = [Frame { position: [3., 0., 4.], ..start }, Frame { position: [-6., 0., 16.], ..start }];
        let mut frames = [0., 0.125, 0.25, 0.625, 1.].map(|parameter| Frame { parameter, ..start });
        transform_frames(&mut frames, &guides, 20.).unwrap();
        assert_eq!(frames[1].position, [1.5, 0., 2.]);
        assert_eq!(frames[2].position, guides[0].position);
        assert_eq!(frames[3].position, [-1.5, 0., 10.]);
        assert_eq!(frames[4].position, guides[1].position);
    }

    #[test]
    fn long_guide_chains_follow_every_bend_and_weld_every_seam() {
        for mode in [ReadMode::Compile, ReadMode::Collision] {
            let mut g = strip(0.);
            let mut modifier = Deformation { mode, ..straight(0., 21.) };
            // Equal chords put every shared seam on a guide. Bend alternate guides sideways.
            modifier.guides = (1..=21)
                .map(|i| {
                    let mut guide = modifier.transform;
                    guide[9] = (i % 2) as f32 * 0.25;
                    guide[11] = i as f32;
                    guide
                })
                .collect();
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
            assert_eq!(g.faces.len(), 21);
            for ((face, _), guide) in g.faces.iter().zip(&modifier.guides) {
                let end = g.positions[face[3] as usize];
                assert!(length(difference(end, [guide[9], 0., guide[11]])) < 1e-4, "{end:?} {guide:?}");
            }
            for pair in g.faces.windows(2) {
                assert_eq!(pair[0].0[2], pair[1].0[1]);
                assert_eq!(pair[0].0[3], pair[1].0[0]);
            }
        }
    }

    #[test]
    fn two_guides_bend_the_shared_seam_and_keep_both_faces() {
        for mode in [ReadMode::Compile, ReadMode::Collision] {
            let mut g = strip(0.);
            let mut modifier = Deformation { mode, ..straight(0., 2.) };
            let mut middle = modifier.transform;
            middle[9] = 0.5;
            middle[11] = 1.;
            modifier.guides.insert(0, middle);
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();

            assert_eq!(g.faces.len(), 2);
            let (first, second) = (&g.faces[0].0, &g.faces[1].0);
            assert_eq!(first[2], second[1]);
            assert_eq!(first[3], second[0]);
            assert_eq!(g.positions[first[0] as usize], [0., 0., 0.]);
            assert_eq!(g.positions[first[3] as usize], [0.5, 0., 1.]);
            assert_eq!(g.positions[second[3] as usize], [0., 0., 2.]);
        }
    }

    #[test]
    fn short_guides_compress_one_tile() {
        for mode in [ReadMode::Compile, ReadMode::Collision] {
            let mut g = strip(0.);
            let modifier = Deformation { mode, ..straight(0., 0.49) };
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
            assert_eq!(g.faces.len(), 1);
            let (face, material) = &g.faces[0];
            assert_eq!(*material, 7);
            assert_eq!(
                face.iter().map(|&v| g.positions[v as usize][2]).collect::<Vec<_>>(),
                [0., 0., 0.49, 0.49]
            );
        }
    }

    #[test]
    fn short_guides_move_faces_without_creating_them_again() {
        let mut g = strip(0.);
        // An unselected face shares a side. One of its corners is welded with the strip.
        g.positions.extend([[0., 0.3995, 1.], [0., 0.4, 2.], [0., 0., 2.]]);
        for (face, group) in [(vec![1, 4, 3], 0), (vec![3, 4, 5, 6], 1)] {
            g.normals.push(face_normal(&g.positions, &face));
            g.face_uvs.push(vec![[0.; 2]; face.len()]);
            g.ages.push((0, g.faces.len() as u32));
            g.faces.push((face, 8));
            g.face_groups.push(group);
        }
        g.group_parents.push(u32::MAX);
        let ages = g.ages.clone();
        let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 0.49) };
        apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
        assert_eq!(g.ages, ages);
        assert_eq!(g.face_groups, [0, 0, 1]);
        let z = |f: usize| g.faces[f].0.iter().map(|&v| g.positions[v as usize][2]).collect::<Vec<_>>();
        assert_eq!(z(0), [0., 0., 0.49, 0.49]);
        assert_eq!(z(2), [0.49, 0.49, 2., 2.]);
        assert_eq!(g.faces[0].0[2], g.faces[2].0[1]);
        assert_eq!(g.normals[2], face_normal(&g.positions, &g.faces[2].0));
    }

    #[test]
    fn short_collision_guide_uses_first_corner_on_tied_planes() {
        for (face, expected) in [(vec![2, 4, 5, 3], 0.49 - 4e-6), (vec![3, 2, 4, 5], 0.49)] {
            let mut g = strip(0.);
            g.positions[2][2] -= 8e-6;
            g.positions.extend([[0., 0.4, 2.], [0., 0., 2.]]);
            g.faces.push((face, 7));
            g.face_groups.push(0);
            g.face_uvs.push(g.face_uvs[0].clone());
            g.normals.push(g.normals[0]);
            g.ages.push((0, 1));
            let modifier = Deformation {
                mode: ReadMode::Collision,
                center: [0., 0.2, 1.],
                half: [0., 0.2, 1.],
                ..straight(0., 0.98)
            };
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
            let middle: Vec<_> =
                g.positions.iter().map(|p| p[2]).filter(|z| (z - 0.49).abs() < 0.1).collect();
            assert_eq!(middle.len(), 2);
            assert!(middle.iter().all(|z| (z - expected).abs() < 1e-6), "{middle:?}");
        }
    }

    #[test]
    fn short_collision_guide_accepts_more_groups_than_references() {
        let mut g = strip(0.);
        g.group_parents = vec![u32::MAX, 0];
        g.faces.push((g.faces[0].0.clone(), 9));
        g.face_groups = vec![0, 1];
        g.face_uvs.push(g.face_uvs[0].clone());
        g.normals.push(g.normals[0]);
        g.ages.push((0, 1));
        let modifier = Deformation { mode: ReadMode::Collision, ..straight(0., 0.49) };
        apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
        assert_eq!(g.face_groups, [0, 1]);
    }

    #[test]
    fn invalid_guides_fail_before_replacing_faces() {
        let mut g = strip(0.);
        let original = g.clone();
        let error = apply(std::slice::from_mut(&mut g), &[(0, 0)], &straight(0., 0.), &mut Slots::default())
            .unwrap_err();
        assert!(error.to_string().contains("guide length"), "{error}");
        let mut modifier = straight(0., 1.);
        modifier.guides.push(modifier.guides[0]);
        let error =
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap_err();
        assert!(error.to_string().contains("guide segment"), "{error}");
        modifier.guides.push(modifier.guides[0]);
        let error =
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap_err();
        assert!(error.to_string().contains("guide segment"), "{error}");
        modifier.guides.clear();
        let error =
            apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap_err();
        assert!(error.to_string().contains("explicit guide"), "{error}");
        assert_eq!(g.positions, original.positions);
        assert_eq!(g.faces, original.faces);
        assert_eq!(g.ages, original.ages);
    }

    #[test]
    fn coplanar_faces_need_positive_overlap() {
        let positions = [
            [0., 0., 0.],
            [2., 0., 0.],
            [0., 2., 0.],
            [2., 2., 0.],
            [2., 0.5, 0.],
            [0.5, 2., 0.],
            [0.5, 0.5, 0.],
        ];
        let check =
            |face| check_coplanar(&positions, &[(vec![0, 1, 2], 0), (face, 0)], &[0, 0], &[0], &[false; 2]);
        check(vec![1, 2, 3]).unwrap();
        check(vec![4, 5, 3]).unwrap();
        assert!(check(vec![1, 6, 3]).is_err());
        let faces = [(vec![0, 1, 2], 0), (vec![1, 6, 3], 0)];
        assert!(check_coplanar(&positions, &faces, &[0, 0], &[0], &[true; 2]).is_err());
    }

    #[test]
    fn unsupported_intersections_report_the_group_and_elements() {
        let positions = [[0., 0., 0.], [1., 0., 0.], [0., 1., 0.], [0.5, 0., 0.], [0., 0., 1.]];
        let mut faces = [(vec![0, 1, 2], 0), (vec![3, 2, 4], 0)];
        let error = check_edges(&positions, &faces, &[1, 1], &[1]).unwrap_err();
        assert!(error.to_string().contains("vertex 3 on edge 0-1 in group 1"), "{error}");
        faces[1].0 = vec![2, 3, 0];
        let error = check_coplanar(&positions, &faces, &[1, 1], &[1], &[false; 2]).unwrap_err();
        assert!(error.to_string().contains("faces 1 and 0 in group 1"), "{error}");
        let mut mesh = mesh(&positions, &faces, &[1, 1]);
        let error = clean_group(&mut mesh, 1).unwrap_err();
        assert!(error.to_string().contains("in group 1"), "{error}");
    }

    // One side of a seam has a vertex in the middle of the other side's edge.
    // The loader cuts the long face there and joins both halves to the vertex.
    #[test]
    fn collision_vertices_split_the_edges_they_lie_on() {
        let positions = [
            [0., 0., 0.],
            [0., 2., 0.],
            [-1., 2., 0.],
            [-1., 0., 0.],
            [0., 0., 0.],
            [0., 1., 0.],
            [1., 0., 0.],
        ];
        let faces = [(vec![0, 1, 2, 3], 3), (vec![4, 6, 5], 5)];
        let mut mesh = mesh(&positions, &faces, &[0, 0]);
        clean_group(&mut mesh, 0).unwrap();
        assert!(mesh.split);
        let (_, faces, uvs, _) = mesh.finish();
        // Newest vertices come first, so vertex 4 survives the weld with 0.
        assert_eq!(faces, [(vec![4, 6, 5], 5), (vec![1, 2, 5], 3), (vec![2, 3, 4, 5], 3)]);
        assert!(faces.iter().zip(&uvs).all(|((face, _), uv)| face.len() == uv.len()));
    }

    // The final weld moves the last vertex into each gap, so after welding 3 into
    // 6 it would keep 2 instead of 4. Insertion welds edge ends in list order first.
    #[test]
    fn insertion_picks_the_surviving_edge_ends_before_the_final_weld() {
        let positions = [
            [3., 0., 1.],
            [3., 1., 1.],
            [2., 0., 2e-6],
            [0., 0., 2e-6],
            [2., 0., 0.],
            [1., 1., 0.],
            [0., 0., 0.],
            [-1., 0., 1.],
            [-1., 1., 1.],
        ];
        let faces = [(vec![0, 1, 2], 0), (vec![3, 4, 5], 0), (vec![6, 7, 8], 0)];
        let mut mesh = mesh(&positions, &faces, &[0; 3]);
        clean_group(&mut mesh, 0).unwrap();
        assert!(!mesh.split);
        let (_, faces, _, _) = mesh.finish();
        assert_eq!(faces, [(vec![0, 1, 4], 0), (vec![6, 4, 5], 0), (vec![6, 7, 8], 0)]);
    }

    #[test]
    fn rebuilt_faces_have_at_most_four_corners() {
        let positions = [
            [0., 0., 0.],
            [0., 2., 0.],
            [-1., 2., 0.],
            [-2., 1., 0.],
            [-1., 0., 0.],
            [0., 1., 0.],
            [1., 0., 0.],
            [1., 1., 0.],
        ];
        for (face, polygon) in [(vec![0, 1, 2, 4], false), (vec![0, 1, 2, 3, 4], true)] {
            let mut mesh = mesh(&positions, &[(face, 0), (vec![5, 6, 7], 0)], &[0, 0]);
            clean_group(&mut mesh, 0).unwrap();
            assert!(mesh.split);
            assert_eq!(mesh.polygon, polygon);
        }
    }

    #[test]
    fn vertices_beside_an_edge_do_not_split_it() {
        for (x, split) in [(0., true), (0.004, true), (0.005, false), (0.1, false)] {
            let positions =
                [[0., 0., 0.], [0., 2., 0.], [-1., 1., 0.], [x, 1., 0.], [1., 0.5, 0.], [1., 1.5, 0.]];
            let mut mesh = mesh(&positions, &[(vec![0, 1, 2], 0), (vec![3, 4, 5], 0)], &[0, 0]);
            clean_group(&mut mesh, 0).unwrap();
            assert_eq!(mesh.split, split, "{x}");
        }
    }

    #[test]
    fn unknown_vertex_order_rejects_a_split() {
        let seam = || {
            let mut g = strip(0.);
            g.positions.extend([[0., 0.2, 0.], [0., 0.2, 1.], [1., 0.2, 1.]]);
            g.faces.push((vec![4, 5, 6], 5));
            g.face_uvs.push(vec![[0.; 2]; 3]);
            g.face_groups.push(0);
            g.normals.push(face_normal(&g.positions, &g.faces[1].0));
            g.ages.push((0, 1));
            g
        };
        let modifier = Deformation { mode: ReadMode::Collision, ..straight(0.5, 1.) };
        let mut g = seam();
        apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut Slots::default()).unwrap();
        assert!(g.faces.len() > 2);
        let mut slots = Slots::default();
        slots.unknown = true;
        let mut g = seam();
        let error = apply(std::slice::from_mut(&mut g), &[(0, 0)], &modifier, &mut slots).unwrap_err();
        assert!(error.to_string().contains("unknown vertex order"), "{error}");
        assert_eq!(g.faces, seam().faces);
    }

    // The first copy reuses the source slots, last freed first. Later copies
    // follow in order. Copied edges keep the direction of their source.
    #[test]
    fn deformations_reuse_vertex_slots_and_keep_edge_directions() {
        let mut slots = Slots::default();
        let mut g = [strip(0.)];
        slots.sync(&g);
        assert_eq!(slots.replace(&g, &[(0, 0)], 6), [0, 3, 2, 1, 4, 5]);
        let mut slots = Slots::default();
        g[0].edges = vec![[0, 3]];
        slots.sync(&g);
        assert!(slots.reversed(0, [3, 0]) && !slots.reversed(0, [1, 2]));
        assert_eq!(slots.replace(&g, &[(0, 0)], 4), [3, 0, 2, 1]);
    }
}
