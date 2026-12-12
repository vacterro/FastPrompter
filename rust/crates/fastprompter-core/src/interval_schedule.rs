//! Search a local clock window without constructing a datetime per boundary.

const DAY: u32 = 1440;

/// Return the zero-based boundary number, relative to the first aligned
/// minute. Both ends are inclusive, including a one-minute window.
pub fn window_probe(first: u32, period: u32, start: u32, end: u32, limit: u32) -> Option<u32> {
    if first >= DAY || start >= DAY || end >= DAY || period == 0 {
        return None;
    }
    // Every reachable wall minute repeats after at most DAY probes.
    let mut index = 0;
    let mut minute = first;
    while index < limit.min(DAY) {
        let open = if start <= end {
            (start..=end).contains(&minute)
        } else {
            minute >= start || minute <= end
        };
        if open {
            return Some(index);
        }
        // Jump directly to the first aligned boundary at or past opening.
        let gap = (start + DAY - minute) % DAY;
        let skip = gap.div_ceil(period);
        index += skip;
        minute = (minute + skip * (period % DAY)) % DAY;
        if minute == first {
            break;
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn respects_probe_budget_and_window_edges() {
        assert_eq!(window_probe(0, 1, 1439, 1439, 1439), None);
        assert_eq!(window_probe(0, 1, 1439, 1439, 1440), Some(1439));
        assert_eq!(window_probe(0, 60, 1, 1, 2000), None);
        assert_eq!(window_probe(360, 20, 1320, 360, 1), Some(0));
        assert_eq!(window_probe(361, 20, 1320, 360, 49), Some(48));
        assert_eq!(window_probe(1400, 100, 60, 60, 2), Some(1));
    }
}
