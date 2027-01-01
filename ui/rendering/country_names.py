import pygame
import math
import data.constants as c
from data import queries
from ui.rendering.font_manager import fonts

from ui.rendering import map_utils

APPLY_TILT_TO_TEXT = True
SHADOW_COLOR = (20, 20, 20)

# Toggle this to False if you want to strictly hide names on areas <= 3 provinces
SHOW_SMALL_TERRITORY_NAMES = False

NAME_MIN_TILES_TO_SHOW = 3      # when to ignore showing islands
NAME_ABS_MIN_TILES_TO_SHOW = 1  # if a country only has this many tiles


# A name's source surface, landmass geometry, zoom and tilt completely define
# its transformed pixels.  Retain the modest set visible at nearby zoom levels
# so an idle planning frame only blits text instead of scaling, rotating and
# tilting every label again.
_TRANSFORMED_NAME_CACHE_LIMIT = 512

#: How many degrees a name can lean past vertical before it turns to read from the other end.
MAX_NAME_LEAN = 30


def readable_angle(angle, previous):
    """Return the angle or its opposite direction, whichever needs the smaller turn and is still readable."""
    return min((choice for choice in (angle - 180, angle, angle + 180) if abs(choice) <= 90 + MAX_NAME_LEAN),
               key=lambda choice: abs(choice - previous))


def clear_country_name_cache(map_screen):
    """Clears cached name surfaces so they are re-rendered on the next update."""
    if hasattr(map_screen, 'country_name_surfs'):
        delattr(map_screen, 'country_name_surfs')
    if hasattr(map_screen, 'faction_name_surfs'):
        delattr(map_screen, 'faction_name_surfs')
    if hasattr(map_screen, '_country_name_transform_cache'):
        map_screen._country_name_transform_cache.clear()
    if hasattr(map_screen, '_country_name_blob_sort_cache'):
        delattr(map_screen, '_country_name_blob_sort_cache')


def _transformed_name_surfaces(map_screen, surf, shadow, blob, smooth=False):
    """Return cached transformed text for a label at the current camera view.

    smooth blends the pixels of the text. The game map keeps them sharp.
    """
    cache = getattr(map_screen, '_country_name_transform_cache', None)
    if cache is None:
        cache = {}
        map_screen._country_name_transform_cache = cache

    land_scale = min(blob['length'] / surf.get_width(),
                     (blob['thickness'] * 0.8) / surf.get_height())
    land_scale = min(max(land_scale, 0.05), 1.0)
    scaled_w = int(surf.get_width() * map_screen.camera.zoom * land_scale)
    scaled_h = int(surf.get_height() * map_screen.camera.zoom * land_scale)
    if scaled_w <= 0 or scaled_h <= 0:
        return None, None

    angle = blob.get('angle', 0)
    key = (id(surf), id(shadow), scaled_w, scaled_h, angle,
           map_screen.camera.tilt_factor, APPLY_TILT_TO_TEXT)
    cached = cache.get(key)
    if cached is not None:
        return cached

    scale = pygame.transform.smoothscale if smooth else pygame.transform.scale
    scaled_text = scale(surf, (scaled_w, scaled_h))
    scaled_shadow = scale(shadow, (scaled_w, scaled_h))
    if abs(angle) > 2:
        if smooth:
            scaled_text = pygame.transform.rotozoom(scaled_text, angle, 1)
            scaled_shadow = pygame.transform.rotozoom(scaled_shadow, angle, 1)
        else:
            scaled_text = pygame.transform.rotate(scaled_text, angle)
            scaled_shadow = pygame.transform.rotate(scaled_shadow, angle)

    scaled_text = map_utils.apply_tilt(
        scaled_text, map_screen.camera.tilt_factor, APPLY_TILT_TO_TEXT)
    scaled_shadow = map_utils.apply_tilt(
        scaled_shadow, map_screen.camera.tilt_factor, APPLY_TILT_TO_TEXT)

    if len(cache) >= _TRANSFORMED_NAME_CACHE_LIMIT:
        cache.clear()
    cache[key] = (scaled_text, scaled_shadow)
    return scaled_text, scaled_shadow

def draw_country_names(map_screen, surface, *, smooth=False):
    """Draw a name on each landmass. A landmass can carry an opacity from 0 to 255."""
    # --- LAYER 3.5: COUNTRY NAMES ---
    # Keep tactical unit selection clear; active games follow the Names toggle.
    if map_screen.show_country_names and not (map_screen.session.tactical_mode and map_screen.session.selection_mode):

        # 2 & 3. Draw the names at full opacity whenever the player has
        # enabled them.  Zoom changes their scale, never their visibility.
        if hasattr(map_screen, 'country_text_blobs'):

            # 1. Cache text surfaces once to save performance. Only countries
            # with a landmass or core blob are ever drawn, and a scenario lists
            # many more countries than it places, so render only those.
            # update_country_centers clears this cache whenever the blobs change.
            if not hasattr(map_screen, 'country_name_surfs'):
                map_screen.country_name_surfs = {}
                map_screen.faction_name_surfs = {} # Cache faction text globally
                placed = {blob["owner"] for blob in map_screen.country_text_blobs}
                placed.update(blob["owner"] for blob in map_screen.core_text_blobs)

                # Use your biggest font preset for maximum resolution before scaling down
                name_font = fonts.get("country_name_display")
                for c_id in placed:
                    data = map_screen.world.nation_data.get(c_id)
                    if data is None:
                        continue
                    # Cache normal country name
                    disp = data.get("name", c_id).upper()
                    surf = name_font.render(disp, True, c.COLOR_WHITE).convert_alpha()
                    shadow = name_font.render(disp, True, SHADOW_COLOR).convert_alpha()
                    map_screen.country_name_surfs[c_id] = (surf, shadow)

                    # Cache faction name
                    fac = queries.get_country_faction(c_id, map_screen.world.nation_data).upper()
                    if fac:
                        f_surf = name_font.render(fac, True, c.COLOR_WHITE).convert_alpha()
                        f_shadow = name_font.render(fac, True, SHADOW_COLOR).convert_alpha()
                        map_screen.faction_name_surfs[c_id] = (f_surf, f_shadow)

            drawn_countries = {} # The strongest opacity of each country's names so far
            drawn_factions = set() # Keep track of which factions have already been drawn!
            
            # Pick which blobs to use based on map mode
            if map_screen.base_layer == "CORES" and hasattr(map_screen, 'core_text_blobs'):
                active_blobs = map_screen.core_text_blobs
            else:
                active_blobs = map_screen.country_text_blobs
            
            # Sort largest spatial spread to smallest so mainlands are always
            # processed first. Blob lists change only at explicit refreshes.
            sort_cache = getattr(map_screen, '_country_name_blob_sort_cache', None)
            sort_key = (id(active_blobs), map_screen.base_layer)
            if sort_cache is not None and sort_cache[0] == sort_key:
                sorted_blobs = sort_cache[1]
            else:
                sorted_blobs = tuple(sorted(
                    active_blobs, key=lambda b: b["spread"], reverse=True))
                map_screen._country_name_blob_sort_cache = (sort_key, sorted_blobs)
            
            for blob in sorted_blobs:
                country = blob["owner"]
                opacity = blob.get("opacity", 255)

                # Skip small island groups based on the toggle and if the country already has a name.
                # A name that fades out leaves the rest of its opacity to the country's next small name.
                if blob["count"] <= NAME_MIN_TILES_TO_SHOW:
                    opacity = min(opacity, 255 - drawn_countries.get(country, 0))
                    if opacity <= 0:
                        continue
                    if blob["count"] < NAME_ABS_MIN_TILES_TO_SHOW and not SHOW_SMALL_TERRITORY_NAMES:
                        continue

                # Check which mode we are in to swap the lookup table
                if map_screen.base_layer == "FACTIONS":
                    # If we are in Faction mode, skip countries without factions
                    fac_name = queries.get_country_faction(country, map_screen.world.nation_data).upper()
                    if not fac_name:
                        continue
                    
                    # The faction name appears on EVERY country in the faction,
                    # rather than just once for the whole faction!
                    surf, shadow = map_screen.faction_name_surfs.get(country, (None, None))
                else:
                    surf, shadow = map_screen.country_name_surfs.get(country, (None, None))
                    
                if not surf: continue

                cx, cy = blob["cx"], blob["cy"]
                
                # Wrap logic for looped maps
                offsets = [0, -map_screen.world.map_w, map_screen.world.map_w] if map_screen.world.loop_map else [0]
                for offset in offsets:
                    sx, sy = queries.world_to_screen((cx, cy), map_screen, offset)

                    # Frustum Culling: Only draw if it's actually on the screen
                    if -200 < sx < surface.get_width() + 200 and 0 < sy < surface.get_height():
                        
                        scaled_text, scaled_shadow = _transformed_name_surfaces(
                            map_screen, surf, shadow, blob, smooth)
                        if scaled_text is not None:
                            # Two landmasses of one country can share these surfaces.
                            scaled_text.set_alpha(opacity)
                            scaled_shadow.set_alpha(opacity)
                            # Center the rotated rect exactly on the calculated coordinates
                            txt_rect = scaled_text.get_rect(center=(int(sx), int(sy)))
                            
                            surface.blit(scaled_shadow, (txt_rect.x + 2, txt_rect.y + 2))
                            surface.blit(scaled_text, txt_rect)
                            
                            # Record that this text block has successfully been drawn
                            drawn_countries[country] = max(opacity, drawn_countries.get(country, 0))
                            if map_screen.base_layer == "FACTIONS":
                                fac_name = queries.get_country_faction(country, map_screen.world.nation_data).upper()
                                drawn_factions.add(fac_name)

def label_shape(centers):
    """Return the middle, size, spread, and angle of a label that follows these map points."""
    count = len(centers)

    # 1. Average center (Mean) using unwrapped coordinates
    avg_x = sum(cx for cx, cy in centers) / count
    avg_y = sum(cy for cx, cy in centers) / count

    # 2. Covariance Matrix calculations (for rotation and scale)
    c_xx = sum((cx - avg_x)**2 for cx, cy in centers) / count
    c_yy = sum((cy - avg_y)**2 for cx, cy in centers) / count
    c_xy = sum((cx - avg_x) * (cy - avg_y) for cx, cy in centers) / count

    # Calculate angle (math.atan2 handles division by zero safely)
    # atan2 returns radians, we need degrees. Pygame rotates counter-clockwise.
    angle_rad = 0.5 * math.atan2(2 * c_xy, c_xx - c_yy)

    # 3. Calculate Principal Axes (Length and Thickness) via Eigenvalues
    W = (c_xx + c_yy) / 2.0
    D = math.sqrt(((c_xx - c_yy) / 2.0)**2 + c_xy**2)

    major_variance = max(W + D, 1.0)
    minor_variance = max(W - D, 1.0)

    # Convert variance to spatial distance.
    # 3.0 is a tuning constant (adjust if all text is globally too big/small)
    return {
        "cx": avg_x,
        "cy": avg_y,
        "length": math.sqrt(major_variance) * 3.0,
        "thickness": math.sqrt(minor_variance) * 3.0,
        "spread": math.sqrt(c_xx + c_yy),
        "angle": -math.degrees(angle_rad),
    }


def landmass_blobs(map_screen, grouping_key_func):
    """Return the visual center, rotation, and spread of every connected landmass.

    grouping_key_func gives the country that a province belongs to.
    """
    blobs = []
    visited = set()

    # Iterate through every province by ID
    for prov_id, prov in map_screen.world.id_to_province.items():
        if prov_id in map_screen.extreme_hidden_provinces:
            continue

        group_val = grouping_key_func(prov)
        if not group_val or group_val in c.UNPLAYABLE_COUNTRIES:
            continue

        # If we haven't checked this province yet, it's a new landmass
        if prov_id not in visited:
            comp = []
            unwrapped_centers = []
            queue = [(prov, prov["center"][0], prov["center"][1])]
            visited.add(prov_id)

            # Flood-fill to find all connected provinces with the SAME grouping key
            while queue:
                curr, uw_x, uw_y = queue.pop(0)
                comp.append(curr)
                unwrapped_centers.append((uw_x, uw_y))

                for n_id in curr.get("neighbors", []):
                    if n_id not in visited:
                        n_prov = map_screen.world.id_to_province.get(n_id)
                        if n_prov and grouping_key_func(n_prov) == group_val:
                            visited.add(n_id)

                            n_cx, n_cy = n_prov["center"]
                            dx = n_cx - (uw_x % map_screen.world.map_w)

                            if map_screen.world.loop_map:
                                if dx > map_screen.world.map_w / 2:
                                    dx -= map_screen.world.map_w
                                elif dx < -map_screen.world.map_w / 2:
                                    dx += map_screen.world.map_w

                            next_uw_x = uw_x + dx

                            queue.append((n_prov, next_uw_x, n_cy))

            count = len(comp)
            if count == 0: continue

            shape = label_shape(unwrapped_centers)
            if map_screen.world.loop_map:
                shape["cx"] %= map_screen.world.map_w
            # Reusing "owner" key so the renderer accepts it generically
            blobs.append({"owner": group_val, **shape, "count": count})
    return blobs

def update_country_centers(map_screen):
    # Calculates the visual center, rotation, and physical spread for every country landmass.
    
    timer = pygame.time.get_ticks()

    # Text source and landmass geometry have changed together.
    clear_country_name_cache(map_screen)

    # Generate separate blobs for political owners and primary cores
    map_screen.country_text_blobs = landmass_blobs(map_screen, lambda p: p.get("owner"))
    map_screen.core_text_blobs = landmass_blobs(map_screen, lambda p: p.get("cores")[0] if p.get("cores") else None)

    print(f"Country centers / names refreshed in {pygame.time.get_ticks() - timer} ms")
