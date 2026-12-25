import pygame
import data.constants as c

# ==========================================
# LAYOUT
# ==========================================

MINIMAP_WIDTH = 240
MINIMAP_MARGIN_X = 20
MINIMAP_MARGIN_Y = 80
MINIMAP_BORDER_COLOR = (100, 100, 100)


def minimap_rect(map_screen, screen_width, screen_height):
    """Return the shared minimap bounds used by drawing and top-right layout."""
    map_aspect = map_screen.world.map_h / map_screen.world.map_w
    mini_w = MINIMAP_WIDTH
    mini_h = int(mini_w * map_aspect)
    return pygame.Rect(screen_width - mini_w - MINIMAP_MARGIN_X,
                       screen_height - mini_h - MINIMAP_MARGIN_Y,
                       mini_w, mini_h)


def _composite(source, fog, size, water_color):
    """The miniature as it looks over one flat water color."""
    # Composite the chroma-key source *before* smoothing. Smoothscale
    # turns #ff00ff into near-pink edge/interior pixels (#fd00fd, etc.),
    # which a colorkey applied afterwards cannot remove.
    composite = pygame.Surface(source.get_size())
    composite.fill(water_color)
    composite.blit(source, (0, 0))
    # The full-size renderer places this alpha-black layer immediately
    # after the active map. Doing it before scaling gives the overview the
    # same visibility information without revealing hidden provinces.
    if fog is not None and fog.get_size() == source.get_size():
        composite.blit(fog, (0, 0))
    return pygame.transform.smoothscale(composite, size)


def _map_image(map_screen, size, ocean_color):
    """Return the miniaturized active map layer over the current ocean color.

    The ocean color changes with every zoom step, but the layer does not. The
    cache keeps the miniature over black water, and how much water shows in
    each pixel: the difference between white and black water.
    """
    source = map_screen.active_map
    if source is None:
        return None
    fog = map_screen.fog_map
    key = (id(source), source.get_size(), id(fog),
           fog.get_size() if fog is not None else None, tuple(size))
    cached = map_screen._minimap_image_cache
    if not cached or cached[0] != key:
        land = _composite(source, fog, size, c.COLOR_BLACK)
        water = _composite(source, fog, size, c.COLOR_WHITE)
        water.blit(land, (0, 0), special_flags=pygame.BLEND_RGB_SUB)
        cached = (key, land, water)
        map_screen._minimap_image_cache = cached
    _, land, water = cached
    image = water.copy()
    image.fill(ocean_color, special_flags=pygame.BLEND_RGB_MULT)
    image.blit(land, (0, 0), special_flags=pygame.BLEND_RGB_ADD)
    return image


def draw_minimap(map_screen, surface, screen_width, screen_height):
    rect = minimap_rect(map_screen, screen_width, screen_height)
    mx, my, mini_w, mini_h = rect

    # Match the main renderer: chroma-key water in political layers reveals
    # the normal dynamic ocean color rather than a pink/black backing surface.
    ocean_color = map_screen.bg_color
    pygame.draw.rect(surface, ocean_color, rect)
    # Show the same political/terrain layer as the main map.  The fallback is
    # retained for lightweight tools that do not construct an active surface.
    image = _map_image(map_screen, rect.size, ocean_color)
    if image is not None:
        surface.blit(image, rect.topleft)
    pygame.draw.rect(surface, MINIMAP_BORDER_COLOR, rect, 1)
    
    # --- UI Offset Logic ---
    visible_map_width = screen_width - c.UI_LEFT_OFFSET

    # 1. Calculate how many 'world pixels' the red bar covers
    world_ui_offset = c.UI_LEFT_OFFSET / map_screen.camera.zoom
    
    # 2. Wrap the shifted X coordinate so it seamlessly loops around the globe
    wrapped_x = (map_screen.camera.pos.x + world_ui_offset) % map_screen.world.map_w
    
    # 3. Calculate the Start Position (vx)
    vx = (wrapped_x / map_screen.world.map_w) * mini_w + mx
    vy = (map_screen.camera.pos.y / map_screen.world.map_h) * mini_h + my
    
    # 4. Calculate the Width (vw)
    vw = (visible_map_width / map_screen.camera.zoom / map_screen.world.map_w) * mini_w
    vh = ((screen_height - map_screen.total_ui_h) / (map_screen.camera.zoom * map_screen.camera.tilt_factor) / map_screen.world.map_h) * mini_h
    
    # --- Draw with Wrap-around support & Clamping ---
    vx_relative = vx - mx
    
    # Clamp vertical rendering so the yellow box doesn't draw up into the sky/void
    draw_vy = max(my, vy)
    draw_vh = vh - (draw_vy - vy) # Shrink height if we clamped Y
    
    if draw_vh > 0:
        if vx_relative + vw > mini_w:
            # Part A: Draws from vx to the right edge of the minimap
            first_part_w = mini_w - vx_relative
            if first_part_w > 0:
                pygame.draw.rect(surface, (255, 255, 0), (vx, draw_vy, first_part_w, draw_vh), 1)
            
            # Part B: Draws the remainder starting from the left edge (mx)
            second_part_w = vw - first_part_w
            pygame.draw.rect(surface, (255, 255, 0), (mx, draw_vy, second_part_w, draw_vh), 1)
        else:
            pygame.draw.rect(surface, (255, 255, 0), (vx, draw_vy, vw, draw_vh), 1)
