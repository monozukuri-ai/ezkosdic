//! A trimmed centreline alone cannot describe a clipped wide polyline.
//! Test the pen in sheet coordinates, including the parts on either side
//! of a centreline which misses the aperture altogether.

use super::*;

pub(super) enum Filter {
    None,
    Original,
    Trimmed,
}

pub(super) fn normal(frame: Transform, a: Point, b: Point) -> Option<Point> {
    let tangent = unit(frame.inverse()?.vector(sub(b, a)))?;
    Some(frame.vector(perpendicular(tangent)))
}

pub(super) fn strip(a: Point, b: Point, n: Point, widths: [f64; 2]) -> Vec<Edge> {
    let p = mul(n, widths[0] * 0.5);
    let q = mul(n, widths[1] * 0.5);
    polygon(&[add(a, p), add(b, q), sub(b, q), sub(a, p)])
}

fn trimmed_strip(view: &View, frame: Transform, parts: &[Clipped]) -> Option<Vec<Edge>> {
    let rect = view.window.filter(|_| view.boundary.is_empty())?;
    let [part] = parts else { return None };
    let Geometry::Line { start, end } = part.geometry else {
        return None;
    };
    let n = normal(frame, start, end)?;
    let pen = unit(n)?;
    let tangent = unit(sub(end, start))?;
    if edge::dot(pen, tangent).abs() > EPS {
        return None;
    }
    let parallel = rect
        .windows(2)
        .filter_map(|p| unit(sub(p[1], p[0])))
        .any(|u| det(u, pen).abs() < EPS);
    let &widths = part.widths.first()?;
    parallel.then(|| strip(start, end, n, widths))
}

// The projected pen follows the radial direction of the original circle.
// A constant pen bounds two exact conic arcs. For a taper, bound the error
// of linear interpolation using the second derivative of r(t) * (cos, sin).
pub(super) fn band(
    edge: Edge,
    placement: Transform,
    widths: [f64; 2],
    tolerance: f64,
    budget: &mut Budget,
) -> ShapeResult<Vec<Edge>> {
    let Edge::Conic {
        frame,
        start,
        sweep,
        circular,
    } = edge
    else {
        return Ok(Vec::new());
    };
    let scale = det(placement.x(), placement.y()).abs().sqrt();
    let diameter = 2. * det(frame.x(), frame.y()).abs().sqrt();
    let [a, b] = widths.map(|w| w * scale / diameter);
    if !a.is_finite() || !b.is_finite() {
        return Err(Problem::Invalid("Non-finite projected pen"));
    }
    let inner = |w: f64| (1. - w).max(0.);
    if a == b {
        let outer = Edge::Conic {
            frame: frame.scale(1. + a, 1. + a),
            start,
            sweep,
            circular,
        };
        let inside = (a < 1.).then(|| Edge::Conic {
            frame: frame.scale(inner(a), inner(a)),
            start: start + sweep,
            sweep: -sweep,
            circular,
        });
        let mut edges = vec![outer];
        if edge.full() {
            edges.extend(inside);
        } else {
            let end = inside.map_or(frame.origin(), |i| i.point(0.));
            let begin = inside.map_or(frame.origin(), |i| i.point(1.));
            edges.push(Edge::Line(outer.point(1.), end));
            edges.extend(inside);
            edges.push(Edge::Line(begin, outer.point(0.)));
        }
        return Ok(edges);
    }

    let r = length(frame.x()).hypot(length(frame.y()));
    let bound = r * ((1. + a.max(b)) * sweep * sweep + 2. * (b - a).abs() * sweep.abs());
    let n = ((bound / (8. * tolerance)).sqrt().ceil() as usize).max(1);
    if n > 65536 {
        return Err(Problem::Limit);
    }
    budget.charge(2 * (n + 1))?;
    let mut samples: Vec<_> = (0..=n).map(|i| i as f64 / n as f64).collect();
    // A wide pen can close the inner radius partway around the turn.
    let tip = (1. - a) / (b - a);
    if (0. ..1.).contains(&tip) {
        samples.insert((tip * n as f64).ceil() as usize, tip);
    }
    let at = |&t: &f64, outside| {
        let w = (1. - t) * a + t * b;
        let radius = if outside { 1. + w } else { inner(w) };
        let angle = start + t * sweep;
        frame.point([angle.cos() * radius, angle.sin() * radius])
    };
    let points: Vec<_> = samples
        .iter()
        .map(|t| at(t, true))
        .chain(samples.iter().rev().map(|t| at(t, false)))
        .collect();
    Ok(polygon(&points))
}

impl Mask {
    // With the centreline wholly visible, look for any missing part of
    // the stroke. With it wholly outside, look for a visible part.
    fn crosses_pen(&self, edges: &[Edge], visible: bool, budget: &mut Budget) -> ShapeResult<bool> {
        for &edge in edges {
            let spans = self.trim(edge, budget)?;
            if visible && spans != [(0., 1.)] {
                return Ok(true);
            }
            if !visible {
                for (a, b) in spans {
                    budget.charge(self.count())?;
                    let p = edge.point((a + b) / 2.);
                    if self.rings.iter().all(|r| locate(r, p) == Location::Inside) {
                        return Ok(true);
                    }
                }
            }
        }
        if visible || self.rings.len() == 1 {
            self.cuts_interior(edges, budget)
        } else {
            self.aperture_inside(edges, budget)
        }
    }

    pub(super) fn stroke_filter(
        &self,
        drawing: &Drawing,
        index: usize,
        item: &Item,
        cut: &Cut,
        budget: &mut Budget,
    ) -> ShapeResult<Filter> {
        let widths = &item.source.segment_widths;
        if matches!(item.geometry, Geometry::Fill { .. }) || !widths.iter().any(|&w| w != [0., 0.])
        {
            return Ok(Filter::None);
        }
        let view = &drawing.views[index];
        let frame = item
            .source
            .parent_placement
            .map(|p| drawing.placements[p].transform)
            .or(view.model_to_paper)
            .unwrap_or(Transform::IDENTITY);

        if let Cut::Pieces(pieces, _) = cut {
            if !pieces.is_empty() {
                if !item.style.dashes.is_empty() {
                    // Preserve the dash origin before clipping.
                    return Ok(Filter::Original);
                }
                // An orthogonal cut already has the correct end faces.
                // Only the sides could still need a spatial filter.
                let Some(edges) = trimmed_strip(view, frame, pieces) else {
                    return Ok(Filter::Original);
                };
                return Ok(if self.crosses_pen(&edges, true, budget)? {
                    Filter::Trimmed
                } else {
                    Filter::None
                });
            }
        }
        let visible = matches!(cut, Cut::Keep);
        let affected = match &item.geometry {
            Geometry::Line { start, end } => {
                let Some(n) = normal(frame, *start, *end) else {
                    return Ok(Filter::None);
                };
                self.crosses_pen(&strip(*start, *end, n, widths[0]), visible, budget)?
            }
            Geometry::Polyline { points, .. } => {
                for (edge, &w) in points.windows(2).zip(widths) {
                    if w == [0., 0.] {
                        continue;
                    }
                    let Some(n) = normal(frame, edge[0], edge[1]) else {
                        continue;
                    };
                    if self.crosses_pen(&strip(edge[0], edge[1], n, w), visible, budget)? {
                        return Ok(Filter::Original);
                    }
                }
                false
            }
            Geometry::Arc { .. } | Geometry::Ellipse { .. } => {
                let edge = Edge::curve(&item.geometry).unwrap();
                let edges = band(edge, frame, widths[0], self.tolerance, budget)?;
                self.crosses_pen(&edges, visible, budget)?
            }
            _ => false,
        };
        Ok(if affected {
            Filter::Original
        } else {
            Filter::None
        })
    }
}
