//! Filled regions use even-odd loops. Keep analytic boundary pieces when
//! they join unambiguously, including holes and disconnected islands. For
//! coincident edges and touching loops use a bounded polygon intersection.
use super::*;
use crate::drawing::Style;
use clipper2_rust::{
    get_bounds_path, get_bounds_paths, intersect_64, FillRule, Paths64, Point64, Rect64,
};

fn sample(edges: &[Edge], mask: &Mask, budget: &mut Budget) -> ShapeResult<Vec<Point>> {
    let mut points = vec![];
    for edge in edges {
        edge.flatten(mask.tolerance, budget, &mut points)?;
    }
    Ok(points)
}

// A DXF spatial filter accepts a single polygon with no holes. Cut the
// even-odd region into non-overlapping strips through the interior of each
// hole. Work on the same integer grid so neighbouring strips meet exactly.
fn split_holes(paths: Paths64, budget: &mut Budget) -> ShapeResult<Paths64> {
    let mut cuts = Vec::new();
    for p in &paths {
        // Coordinates have absolute value <= 1e14. Accumulate in i128
        // to retain the winding of small holes far from the local origin.
        let area = p
            .iter()
            .zip(p.iter().cycle().skip(1))
            .map(|(a, b)| i128::from(a.x) * i128::from(b.y) - i128::from(a.y) * i128::from(b.x))
            .sum::<i128>();
        if area < 0 {
            let b = get_bounds_path(p);
            cuts.push((b.left + b.right) / 2);
        }
    }
    if cuts.is_empty() {
        return Ok(paths);
    }
    let bounds = get_bounds_paths(&paths);
    cuts.extend([bounds.left, bounds.right]);
    cuts.sort_unstable();
    cuts.dedup();
    let mut result = Vec::new();
    let size = paths.iter().map(Vec::len).sum::<usize>();
    for slab in cuts.windows(2) {
        budget.charge(size + 4)?;
        let rect = Rect64::new(slab[0], bounds.top, slab[1], bounds.bottom);
        let pieces = intersect_64(&paths, &vec![rect.as_path()], FillRule::EvenOdd);
        budget.charge(pieces.iter().map(Vec::len).sum())?;
        result.extend(pieces);
    }
    Ok(result)
}

fn polygons(
    mask: &Mask,
    loops: &[Vec<Edge>],
    separate_holes: bool,
    budget: &mut Budget,
) -> ShapeResult<Vec<Vec<Point>>> {
    let mut paths = loops
        .iter()
        .chain(mask.rings.iter())
        .map(|edges| sample(edges, mask, budget))
        .collect::<ShapeResult<Vec<_>>>()?;
    let Some(origin) = paths.iter().flatten().next().copied() else {
        return Ok(vec![]);
    };
    let mut max = 0_f64;
    for &p in paths.iter().flatten() {
        max = max.max(length(sub(p, origin)));
    }
    if max == 0. {
        return Ok(vec![]);
    }
    // Translate before scaling so small details far from the world origin
    // do not disappear in a fixed-precision integer grid.
    let scale = (1e14 / max).min(1e4 / mask.tolerance);
    if !scale.is_finite() || scale <= 0. {
        return Err(Problem::Limit);
    }
    let mut scaled: Paths64 = paths
        .drain(..)
        .map(|p| {
            p.into_iter()
                .map(|v| {
                    let [x, y] = mul(sub(v, origin), scale);
                    Point64::new(x.round() as i64, y.round() as i64)
                })
                .collect()
        })
        .collect();
    let clips = scaled.split_off(loops.len());
    for clip in clips {
        budget.charge(
            scaled
                .iter()
                .map(Vec::len)
                .sum::<usize>()
                .saturating_add(clip.len()),
        )?;
        scaled = intersect_64(&scaled, &vec![clip], FillRule::EvenOdd);
        if scaled.is_empty() {
            break;
        }
    }
    if separate_holes {
        scaled = split_holes(scaled, budget)?;
    }
    let mut result = vec![];
    for path in scaled {
        if path.len() < 3 {
            continue;
        }
        budget.charge(path.len())?;
        result.push(
            path.into_iter()
                .map(|p| add(origin, mul([p.x as f64, p.y as f64], 1. / scale)))
                .collect(),
        );
    }
    Ok(result)
}

fn intersection(
    mask: &Mask,
    loops: &[Vec<Edge>],
    id: u64,
    budget: &mut Budget,
) -> ShapeResult<Vec<Vec<Segment>>> {
    Ok(polygons(mask, loops, false, budget)?
        .into_iter()
        .map(|points| closed_ring(id, points))
        .collect())
}

fn closed_ring(id: u64, mut points: Vec<Point>) -> Vec<Segment> {
    points.push(points[0]);
    vec![Segment {
        id,
        geometry: Geometry::Polyline {
            points,
            closed: true,
        },
    }]
}

fn exterior(points: &[Point]) -> bool {
    let o = points[0];
    let area = points
        .windows(2)
        .map(|p| det(sub(p[0], o), sub(p[1], o)))
        .sum::<f64>();
    area.is_finite() && area > 0.
}

/// Use the whole camera opening, since a text extent can describe an
/// attribute name instead of its value. A spatial filter cannot represent
/// holes. Never turn an inner contour into a second visible island.
pub(super) fn spatial_filter(
    mask: &Mask,
    view: &View,
    budget: &mut Budget,
) -> ShapeResult<Vec<Vec<Point>>> {
    if let Some(rect) = view
        .window
        .filter(|_| view.window_clip && view.boundary.is_empty())
    {
        return Ok(vec![rect.to_vec()]);
    }
    // The spatial filter is supplementary. A very small sagitta must
    // not invalidate an otherwise exact analytic camera or its labels.
    if mask.edges().any(|e| e.sample_count(mask.tolerance) > 65536) {
        return Ok(Vec::new());
    }
    // Intersecting a shape with itself also resolves self-intersections
    // under the same even-odd rule as the drawing's filled geometry.
    let paths = polygons(mask, &mask.rings[..1], true, budget)?;
    if paths
        .iter()
        .any(|p| !exterior(p) || p.len() > i16::MAX as usize)
    {
        return Ok(Vec::new());
    }
    Ok(paths)
}

/// Clip the opaque interior independently of its stroked edges. A clip
/// edge closes the mask but must never appear as a new terminator stroke.
pub(super) fn blanked_interiors(
    mask: &Mask,
    item: &Item,
    entire_outline: bool,
    budget: &mut Budget,
) -> ShapeResult<Vec<Item>> {
    if !item.source.blanked {
        return Ok(Vec::new());
    }
    let id = item.source.entity_id;
    let outline = Segment {
        id,
        geometry: item.geometry.clone(),
    };
    let (edges, _) = ring(&[outline], mask.tolerance, budget)?;
    if entire_outline && !mask.cuts_interior(&edges, budget)? {
        return Ok(Vec::new());
    }
    // WIPEOUT supports a single exterior. Keep separate regions in
    // separate items so touching strips are never classified as holes.
    let paths = polygons(mask, &[edges], true, budget)?;
    let positive = paths.iter().all(|p| exterior(p));
    let mut regions: Vec<Vec<Vec<Segment>>> = Vec::new();
    for path in paths {
        let ring = closed_ring(id, path);
        if !positive && !regions.is_empty() {
            // Preserve the even-odd hatch if a hole cannot be split.
            regions[0].push(ring);
        } else {
            regions.push(vec![ring]);
        }
    }
    let mut result = Vec::new();
    for loops in regions {
        budget.emit()?;
        let mut source = item.source.clone();
        source.role = Some("terminator_mask");
        source.approximation = Some("Blanked terminator interior clipped as a polygon");
        result.push(Item {
            source,
            style: Style {
                color: Some("#ffffff".into()),
                ..Default::default()
            },
            geometry: Geometry::Fill {
                loops,
                closed: true,
                reordered_loops: 0,
                pattern: None,
                pattern_lines: vec![],
            },
        });
    }
    Ok(result)
}

#[derive(Clone, Copy)]
struct Piece {
    edge: Edge,
    a: f64,
    b: f64,
}
impl Piece {
    fn start(self) -> Point {
        self.edge.point(self.a)
    }
    fn end(self) -> Point {
        self.edge.point(self.b)
    }
}

fn stitch(
    mut pieces: Vec<Piece>,
    id: u64,
    budget: &mut Budget,
) -> ShapeResult<Option<Vec<Vec<Segment>>>> {
    if pieces.len() > 1024 {
        return Ok(None);
    }
    // A shared boundary may be reported by both the subject and
    // the mask. Compare midpoint as well to distinguish opposite arcs.
    let mut distinct: Vec<Piece> = Vec::new();
    for piece in pieces.drain(..) {
        budget.charge(distinct.len())?;
        let mid = piece.edge.point((piece.a + piece.b) / 2.);
        if !distinct.iter().any(|q| {
            ((near(piece.start(), q.start()) && near(piece.end(), q.end()))
                || (near(piece.start(), q.end()) && near(piece.end(), q.start())))
                && near(mid, q.edge.point((q.a + q.b) / 2.))
        }) {
            distinct.push(piece);
        }
    }
    let mut pieces = distinct;
    let mut loops = vec![];
    while let Some(mut piece) = pieces.pop() {
        let origin = piece.start();
        let mut path = vec![];
        loop {
            let end = piece.end();
            path.push(Segment {
                id,
                geometry: piece.edge.subcurve(piece.a, piece.b),
            });
            if near(end, origin) {
                break;
            }
            budget.charge(pieces.len())?;
            let mut matches = pieces
                .iter()
                .enumerate()
                .filter(|(_, p)| near(p.start(), end) || near(p.end(), end));
            let Some((index, _)) = matches.next() else {
                return Ok(None);
            };
            if matches.next().is_some() {
                return Ok(None);
            }
            piece = pieces.swap_remove(index);
            if !near(piece.start(), end) {
                std::mem::swap(&mut piece.a, &mut piece.b);
            }
        }
        if path.len() == 2
            && path
                .iter()
                .all(|s| matches!(s.geometry, Geometry::Line { .. }))
        {
            return Ok(None);
        }
        loops.push(path);
    }
    Ok(Some(loops))
}

pub(super) fn trim(
    mask: &Mask,
    geometry: &Geometry,
    id: u64,
    budget: &mut Budget,
) -> ShapeResult<Cut> {
    let Geometry::Fill {
        loops,
        closed,
        reordered_loops,
        pattern,
        pattern_lines,
    } = geometry
    else {
        unreachable!()
    };

    let mut rings = Vec::new();
    let mut curved = false;
    let mut sampled = false;
    let mut changed = false;
    let mut pieces = vec![];
    for path in loops {
        let (edges, approx) = ring(path, mask.tolerance, budget)?;
        sampled |= approx;
        for &edge in &edges {
            curved |= matches!(edge, Edge::Conic { .. });
            let intervals = mask.trim(edge, budget)?;
            changed |= intervals != [(0., 1.)];
            pieces.extend(intervals.into_iter().map(|(a, b)| Piece { edge, a, b }));
        }
        rings.push(edges);
    }
    if !changed && (!closed || !mask.cuts_interior(&rings.concat(), budget)?) {
        return Ok(Cut::Keep);
    }
    if !closed {
        // An open source boundary has no defined interior. Clip each
        // drawable edge without adding a synthetic closing segment.
        let curves = pieces
            .into_iter()
            .map(|p| p.edge.subcurve(p.a, p.b).into())
            .collect();
        return Ok(Cut::Pieces(
            curves,
            Some("Open fill clipped as boundary curves"),
        ));
    }
    curved |= mask.edges().any(|e| matches!(e, Edge::Conic { .. }));
    let mut stitched = None;
    if curved {
        let subject: Vec<_> = rings.iter().flatten().copied().collect();
        for (i, edges) in mask.rings.iter().enumerate() {
            let mut other = vec![subject.clone()];
            for (j, ring) in mask.rings.iter().enumerate() {
                if j != i {
                    other.push(ring.clone());
                }
            }
            let region = Mask {
                rings: other,
                tolerance: mask.tolerance,
            };
            for &edge in edges {
                let spans = region.trim(edge, budget)?;
                pieces.extend(spans.into_iter().map(|(a, b)| Piece { edge, a, b }));
            }
        }
        stitched = stitch(pieces, id, budget)?;
    }
    let result = if let Some(exact) = stitched {
        exact
    } else {
        sampled |= curved;
        intersection(mask, &rings, id, budget)?
    };
    if result.is_empty() {
        return Ok(Cut::Pieces(vec![], None));
    }
    let note = sampled.then_some("Curved fill boundary sampled to the paper clipping tolerance");
    Ok(Cut::Pieces(
        vec![Geometry::Fill {
            loops: result,
            closed: true,
            reordered_loops: *reordered_loops,
            pattern: pattern.clone(),
            pattern_lines: pattern_lines.clone(),
        }
        .into()],
        note,
    ))
}
