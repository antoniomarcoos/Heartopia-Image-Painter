"""Conservative painting backend for use where mouse automation is permitted."""
from dataclasses import replace
import time


def cell_center(rect, cols, rows, x, y):
    left, top, width, height = rect
    if cols <= 0 or rows <= 0 or width < 2 * cols or height < 2 * rows:
        raise ValueError('Canvas needs at least 2 screen pixels per grid cell. Maximize the window and recalibrate.')
    if not (0 <= x < cols and 0 <= y < rows):
        raise ValueError('Cell outside canvas.')
    return (left + ((2*x+1)*width)//(2*cols), top + ((2*y+1)*height)//(2*rows))


def paint_reliably(engine, cfg, canvas_rect, grid_w, grid_h, get_pixel,
                   options=None, paint_mode='row', skip=None, progress_cb=None,
                   should_stop=None, status_cb=None, verify_cb=None):
    """Paint only explicitly selected cells; verify all attempted cells before success.

    Existing skip decisions are snapshotted before painting. Bucket shortcuts and
    streaming are intentionally not used. No game-specific detection bypass.
    """
    stopped = should_stop or (lambda: False)
    def say(message):
        if status_cb:
            status_cb(message)
    def marker(point):
        if verify_cb:
            verify_cb(point)
    def wait(seconds):
        end = time.monotonic() + seconds
        while not stopped():
            left = end - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(left, .025))
        return False

    cell_center(canvas_rect, grid_w, grid_h, 0, 0)
    if not cfg.main_colors or cfg.shades_panel_button_pos is None or cfg.back_button_pos is None:
        raise RuntimeError('Configure the color palette and its navigation buttons first.')
    base = options or engine.PainterOptions()
    opts = replace(base, mouse_down_s=max(.05, base.mouse_down_s),
                   after_click_delay_s=max(.10, base.after_click_delay_s),
                   panel_open_delay_s=max(.20, base.panel_open_delay_s),
                   shade_select_delay_s=max(.12, base.shade_select_delay_s),
                   enable_drag_strokes=False)
    tol = max(0, min(255, int(getattr(cfg, 'verify_tolerance', 35))))
    settle = max(.10, float(getattr(cfg, 'verify_settle_s', .10)))
    passes = max(1, min(10, int(getattr(cfg, 'verify_max_passes', 3))))
    cache, target = {}, {}
    for y in range(grid_h):
        for x in range(grid_w):
            if stopped():
                return
            if skip and skip(x, y):
                continue
            rgb = get_pixel(x, y)
            if rgb not in cache:
                cache[rgb] = engine._find_best_match(rgb, cfg)
            if cache[rgb] is None:
                raise RuntimeError(f'No palette match at ({x}, {y}).')
            target[x, y] = cache[rgb]
    if not target:
        say('No cells selected for painting.')
        return
    mouse = engine.pyautogui
    old_pause, old_failsafe = mouse.PAUSE, mouse.FAILSAFE
    confirmed = set()
    last_main = last_shade = None
    panel = False

    def tap(point, extra=0.):
        if stopped():
            return False
        mouse.moveTo(*point, duration=max(0., float(opts.move_duration_s)))
        if not wait(.025):
            return False
        pressed = False
        try:
            mouse.mouseDown(button='left')
            pressed = True
            wait(opts.mouse_down_s)
        finally:
            if pressed:
                # Release even if the user moved to the failsafe corner while held.
                old = mouse.FAILSAFE
                try:
                    mouse.FAILSAFE = False
                    mouse.mouseUp(button='left')
                finally:
                    mouse.FAILSAFE = old
        return wait(opts.after_click_delay_s + extra)

    def draw(coords):
        nonlocal last_main, last_shade, panel
        for x, y in coords:
            if stopped():
                return False
            main, shade = target[x, y]
            if last_main is None or main.name != last_main.name:
                if not tap(cfg.back_button_pos) or not tap(main.pos):
                    return False
                if not tap(cfg.shades_panel_button_pos, opts.panel_open_delay_s):
                    return False
                panel = True
                last_main, last_shade = main, None
            if last_shade is None or shade.pos != last_shade.pos:
                if not tap(shade.pos, opts.shade_select_delay_s):
                    return False
                last_shade = shade
            if not tap(cell_center(canvas_rect, grid_w, grid_h, x, y)):
                return False
        return True

    def scan(coords):
        bad = []
        for x, y in coords:
            if stopped():
                return None
            actual = engine.get_screen_pixel_rgb(*cell_center(canvas_rect, grid_w, grid_h, x, y))
            if engine._dist2(actual, target[x, y][1].rgb) > tol * tol:
                bad.append((x, y))
        return bad

    def ordered(coords):
        if str(paint_mode).strip().lower() not in {'color', 'colour', 'paint by color'}:
            return sorted(coords, key=lambda p: (p[1], p[0]))
        return sorted(coords, key=lambda p: (target[p][0].name, target[p][1].pos, p[1], p[0]))

    try:
        mouse.PAUSE = 0
        mouse.FAILSAFE = True
        if stopped():
            return
        if getattr(cfg, 'paint_tool_button_pos', None) is not None:
            if not tap(cfg.paint_tool_button_pos):
                return
        # Work in bounded batches so visible progress is based on screen checks.
        pending = ordered(target)
        for start in range(0, len(pending), 64):
            batch = pending[start:start+64]
            say(f'Painting cells {start+1}-{start+len(batch)} / {len(pending)}')
            if not draw(batch) or not wait(settle):
                return
            bad = scan(batch)
            if bad is None:
                return
            failures = set(bad)
            for p in batch:
                if p not in failures and p not in confirmed:
                    confirmed.add(p)
                    if progress_cb:
                        progress_cb(*p)
        # Full audit catches earlier mistakes and later overwrites; do not rely on
        # cached progress flags or merely on whether the click was dispatched.
        for attempt in range(passes + 1):
            say(f'Full canvas verification {attempt+1}/{passes+1}')
            if not wait(settle):
                return
            bad = scan(target)
            if bad is None:
                return
            failures = set(bad)
            for p in target:
                if p not in failures and p not in confirmed:
                    confirmed.add(p)
                    if progress_cb:
                        progress_cb(*p)
            if not bad:
                if panel and not tap(cfg.back_button_pos):
                    return
                say(f'Verified {len(target)} cells.')
                return
            if attempt == passes:
                sample = ', '.join(str(p) for p in bad[:8])
                raise RuntimeError(f'{len(bad)} cells failed visual verification ({sample}). Recalibrate the canvas/palette; do not assume completion.')
            say(f'Repairing {len(bad)} mismatches')
            # Force palette selection, even when the next group matches the cache.
            last_main = last_shade = None
            if not draw(ordered(bad)):
                return
    finally:
        # Do not click navigation after a stop or exception: the user may have
        # switched windows. Restore shared PyAutoGUI settings regardless.
        mouse.PAUSE, mouse.FAILSAFE = old_pause, old_failsafe
        marker(None)
