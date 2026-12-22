//! Filled regions use even-odd loops. Keep analytic boundary pieces when
//! they join unambiguously, including holes and disconnected islands. For
//! coincident edges and touching loops use a bounded polygon intersection.
use super::*;
use clipper2_rust::{intersect_64, FillRule, Paths64, Point64};

fn sample(edges: &[Edge], mask: &Mask, budget: &mut Budget) -> ShapeResult<Vec<Point>> {
    let mut points = vec![];
    for edge in edges {
        edge.flatten(mask.tolerance, budget, &mut points)?;
    }
    Ok(points)
}

fn intersection(
    mask: &Mask,
    loops: &[Vec<Edge>],
    id: u64,
    budget: &mut Budget,
) -> ShapeResult<Vec<Vec<Segment>>> {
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
    let mut result = vec![];
    for path in scaled {
        if path.len() < 3 {
            continue;
        }
        budget.charge(path.len())?;
        let mut points: Vec<_> = path
            .into_iter()
            .map(|p| add(origin, mul([p.x as f64, p.y as f64], 1. / scale)))
            .collect();
        points.push(points[0]);
        result.push(vec![Segment {
            id,
            geometry: Geometry::Polyline {
                points,
                closed: true,
            },
        }]);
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
    if !changed {
        return Ok(Cut::Keep);
    }
    if !closed {
        // An open source boundary has no defined interior. Clip each
        // drawable edge without adding a synthetic closing segment.
        let curves = pieces
            .into_iter()
            .map(|p| p.edge.subcurve(p.a, p.b))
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
        }],
        note,
    ))
}
