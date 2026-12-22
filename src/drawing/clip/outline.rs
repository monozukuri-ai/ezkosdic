//! Printed pen contours in paper coordinates. Generate each dash before
//! clipping, so a camera cut never resets its phase.
use super::stroke::{band, normal, strip};
use super::*;
use std::f64::consts::TAU;

fn stroke_loop(
    id: u64,
    edges: &[Edge],
    tolerance: f64,
    budget: &mut Budget,
) -> ShapeResult<Vec<Segment>> {
    if edges
        .iter()
        .any(|e| matches!(e, Edge::Conic { circular: true, .. }))
    {
        // Preserve the circular pieces as HATCH bulges, even in a partial
        // sector. Its radial caps are ordinary straight boundary segments.
        return Ok(edges
            .iter()
            .map(|e| Segment {
                id,
                geometry: e.subcurve(0., 1.),
            })
            .collect());
    }
    let mut points = Vec::new();
    for &edge in edges {
        edge.flatten(tolerance, budget, &mut points)?;
    }
    let first = *points
        .first()
        .ok_or(Problem::Invalid("Empty pen contour"))?;
    points.push(first);
    Ok(vec![Segment {
        id,
        geometry: Geometry::Polyline {
            points,
            closed: true,
        },
    }])
}

fn outlined(item: &Item, widths: [f64; 2], loops: Vec<Vec<Segment>>, sampled: bool) -> Item {
    let mut source = item.source.clone();
    source.segment_widths = vec![widths];
    if sampled {
        source.approximation =
            Some("Wide polyline outline sampled to the paper clipping tolerance");
    }
    let mut style = item.style.clone();
    style.line_width = Some(0.);
    style.dashes.clear();
    style.line_type = Some("continuous".into());
    Item {
        source,
        style,
        geometry: Geometry::Fill {
            loops,
            closed: true,
            reordered_loops: 0,
            pattern: None,
            pattern_lines: vec![],
        },
    }
}

// Visible parameter intervals, or (t,t) for a round dot. The dash length
// on an affine image of a circle follows the same equal-area radius as SVG.
fn spans(edge: Edge, pattern: &[f64], width: f64, closed: bool) -> Option<Vec<(f64, f64)>> {
    let solid = || Some(vec![(0., 1.)]);
    if pattern.is_empty() {
        return solid();
    }
    let linear = matches!(edge, Edge::Line(..));
    let distance = match edge {
        Edge::Line(a, b) => length(sub(a, b)),
        Edge::Conic { frame, sweep, .. } => det(frame.x(), frame.y()).abs().sqrt() * sweep.abs(),
    };
    if distance == 0. {
        return solid();
    }
    let period: f64 = pattern.iter().map(|d| d.abs()).sum();
    if !pattern.len().is_multiple_of(2)
        || !period.is_finite()
        || period <= 0.
        || pattern
            .chunks_exact(2)
            .any(|pair| pair[0] < 0. || pair[1] >= 0.)
        || (distance / period).ceil() * (pattern.len() / 2) as f64 > 8192.
    {
        return None;
    }
    let mut marks = vec![];
    let mut first = 0.;
    // A thick pen alone does not turn a regular dash into a round dot.
    // Use the same gap-relative test as the SVG writer.
    let dot = |on: f64, off: f64| on < width.min(-off) * 0.05;
    if let &[on, off] = pattern {
        let remainder = distance % period;
        if dot(on, off) {
            if distance < period {
                // A short closed dotted polygon marks every corner once.
                return if closed {
                    Some(vec![(0., 0.)])
                } else {
                    solid()
                };
            }
            let count = (distance / period).floor() as usize;
            if linear && !closed && count >= 2 {
                marks.push((0., 0.));
                for i in 1..count {
                    let t = (i as f64 * period + remainder / 2.) / distance;
                    marks.push((t, t));
                }
                marks.push((1., 1.));
            } else {
                for i in 0..=count {
                    let t = (i as f64 * period + remainder / 2.) / distance;
                    if closed && t >= 1. {
                        break;
                    }
                    marks.push((t, t));
                }
            }
            return Some(marks);
        }
        if linear && on >= -off {
            // Centre the end strokes just like _centered_dashes in SVG.
            if distance < period {
                return solid();
            }
            let mut end = (on + remainder) * 0.5;
            if end > on {
                if distance < 2. * period {
                    return Some(vec![(0., end / distance), (1. - end / distance, 1.)]);
                }
                end -= period * 0.5;
            }
            first = end - on;
        }
    }
    let cycles = (distance / period).ceil() as usize;
    for i in 0..=cycles {
        let mut pos = first + i as f64 * period;
        for pair in pattern.chunks_exact(2) {
            if pos >= distance {
                return Some(marks);
            }
            if dot(pair[0], pair[1]) {
                let t = (pos + pair[0] * 0.5).clamp(0., distance) / distance;
                marks.push((t, t));
            } else if pos + pair[0] > 0. {
                marks.push((pos.max(0.) / distance, ((pos + pair[0]) / distance).min(1.)));
            }
            pos += pair[0] - pair[1];
        }
    }
    Some(marks)
}

struct Pen<'a> {
    item: &'a Item,
    frame: Transform,
    tolerance: f64,
}

impl Pen<'_> {
    fn dot(&self, center: Point, width: f64, budget: &mut Budget) -> ShapeResult<Item> {
        let r = width * 0.5;
        let x = mul(self.frame.x(), r);
        let y = mul(self.frame.y(), r);
        let circular = (length(x) - length(y)).abs() <= EPS * length(x)
            && edge::dot(x, y).abs() <= EPS * length(x) * length(y);
        let edge = Edge::Conic {
            frame: if circular {
                Transform::frame(center, [length(x), 0.], [0., length(x)])
            } else {
                Transform::frame(center, x, y)
            },
            start: 0.,
            sweep: TAU,
            circular,
        };
        let ring = stroke_loop(self.item.source.entity_id, &[edge], self.tolerance, budget)?;
        Ok(outlined(self.item, [width, width], vec![ring], !circular))
    }

    fn contour(&self, edge: Edge, widths: [f64; 2], budget: &mut Budget) -> ShapeResult<Item> {
        let id = self.item.source.entity_id;
        let (sides, sampled) = match edge {
            Edge::Line(start, end) => {
                let n = normal(self.frame, start, end)
                    .ok_or(Problem::Invalid("Missing pen direction"))?;
                (strip(start, end, n, widths), false)
            }
            Edge::Conic { circular, .. } => (
                band(edge, self.frame, widths, self.tolerance, budget)?,
                !circular || widths[0] != widths[1],
            ),
        };
        let mut loops = Vec::new();
        if edge.full() {
            // Outer circle and the hole of a closed annulus.
            for side in &sides {
                loops.push(stroke_loop(
                    id,
                    std::slice::from_ref(side),
                    self.tolerance,
                    budget,
                )?);
            }
        } else {
            loops.push(stroke_loop(id, &sides, self.tolerance, budget)?);
        }
        Ok(outlined(self.item, widths, loops, sampled))
    }

    fn edge(
        &self,
        edge: Edge,
        w: [f64; 2],
        closed: bool,
        out: &mut Vec<Item>,
        budget: &mut Budget,
    ) -> ShapeResult<bool> {
        if w == [0., 0.] || matches!(edge,Edge::Line(a,b) if a==b) {
            budget.emit()?;
            let mut source = self.item.source.clone();
            source.segment_widths = vec![w];
            let mut style = self.item.style.clone();
            style.line_width = Some(0.);
            out.push(Item {
                source,
                style,
                geometry: edge.subcurve(0., 1.),
            });
            return Ok(true);
        }
        let scale = det(self.frame.x(), self.frame.y()).abs().sqrt();
        budget.charge(self.item.style.dashes.len())?;
        let Some(mut marks) = spans(
            edge,
            &self.item.style.dashes,
            w[0].max(w[1]) * scale,
            closed,
        ) else {
            return Ok(false);
        };
        // Avoid overlapping radial end faces at a full taper's seam.
        if edge.full() && w[0] != w[1] && marks == [(0., 1.)] {
            marks = vec![(0., 0.5), (0.5, 1.)];
        }
        for (a, b) in marks {
            let pair = trim_width(w, a, b);
            if a == b && pair[0] == 0. {
                continue;
            }
            budget.emit()?;
            if a == b {
                out.push(self.dot(edge.point(a), pair[0], budget)?);
            } else {
                let part = if a == 0. && b == 1. {
                    edge
                } else {
                    Edge::curve(&edge.subcurve(a, b)).unwrap()
                };
                out.push(self.contour(part, pair, budget)?);
            }
        }
        Ok(true)
    }
}

/// Generate filled contours before the normal paper clipping pass.
pub(crate) fn outline_strokes(
    drawing: &mut Drawing,
    budget: &mut Budget,
    tol: Option<f64>,
) -> ShapeResult<()> {
    for item in std::mem::take(&mut drawing.entities) {
        let widths = &item.source.segment_widths;
        if !widths.iter().any(|&w| w != [0., 0.]) {
            drawing.entities.push(item);
            continue;
        }
        let view = item.source.view_index.map(|i| &drawing.views[i]);
        let frame = item
            .source
            .parent_placement
            .map(|i| drawing.placements[i].transform)
            .or_else(|| view.and_then(|v| v.model_to_paper))
            .unwrap_or(Transform::IDENTITY);
        let size = view
            .and_then(|v| v.window)
            .map_or(1., |w| length(sub(w[2], w[0])));
        let tolerance = tol.unwrap_or((size * 1e-6).clamp(1e-9, 0.01));
        let pen = Pen {
            item: &item,
            frame,
            tolerance,
        };
        let start = drawing.entities.len();
        let mut complete = true;
        if let Geometry::Polyline { points, closed } = &item.geometry {
            for (pair, &w) in points.windows(2).zip(widths) {
                if !pen.edge(
                    Edge::Line(pair[0], pair[1]),
                    w,
                    *closed,
                    &mut drawing.entities,
                    budget,
                )? {
                    complete = false;
                    break;
                }
            }
        } else if let Some(edge) = Edge::curve(&item.geometry) {
            complete = pen.edge(edge, widths[0], edge.full(), &mut drawing.entities, budget)?;
        } else {
            drawing.entities.push(item);
            continue;
        }
        if !complete {
            drawing.entities.truncate(start);
            warn(
                drawing,
                "dashed-stroke",
                Some(item.source.entity_id),
                "Invalid or dense pattern. Keeping the wide polyline editable",
            )?;
            drawing.entities.push(item);
        }
    }
    Ok(())
}
