import pygame
from ui.rendering import hover_renderer, province_select, overlay_renderer, country_names
from ui.panels import turn_progress
from ui.panels import minimap
from data import queries
from map_logic.diplomacy import faction_leadership
from map_logic import focus_trees, politics
import data.constants as c
from ui.widgets import ui_elements
from ui.rendering.font_manager import fonts
from ui.bars import flag_renderer
from ui.information import tooltip, ui_info_popup as unit_info_popup
from ui.bars import resource_hud, top_bar_text, ui_bars
from screens.game import recruit_ui
from screens.menus import menu
from ui.panels import sidebar_info


# The base and fog surfaces are immutable between explicit map-layer refreshes.
# Panning/zooming changes the source rectangle and destination size, but an idle
# planning screen otherwise asked pygame to rescale the same large surfaces on
# every frame.  Keep a small working set for the settled camera positions; the
# key deliberately includes every camera-derived input to a transform.
_VIEWPORT_SCALE_CACHE_LIMIT = 16
MAP_CHECKERBOARD_SCALE = 0.5
#: Badge on the Politics button while any of the player's axes is moving.
POLITICS_DRIFT_BADGE = "•"


def _draw_setup_checkbox(surface, text, y, *, available, enabled):
    font = fonts.get("normal")
    total_width = 30 + font.size(text)[0]
    x = (surface.get_width() - total_width) // 2
    checkbox = pygame.Rect(x, y, 20, 20)
    background = pygame.Rect(x - 10, y - 5, total_width + 20, 30)
    color = (255, 255, 255) if available else (150, 150, 150)
    pygame.draw.rect(surface, (0, 0, 0, 180), background)
    pygame.draw.rect(surface, color, checkbox, 2)
    if available and enabled:
        pygame.draw.rect(surface, (0, 255, 0), checkbox.inflate(-8, -8))
    surface.blit(font.render(text, True, color), (checkbox.right + 10, y))
    return checkbox


def _scaled_map_region(map_screen, source, source_rect, destination_size):
    """Return a cached scale of one immutable map/fog source rectangle."""
    cache = map_screen._viewport_scale_cache
    if cache is None:
        cache = {}
        map_screen._viewport_scale_cache = cache

    rect_key = (source_rect.x, source_rect.y, source_rect.width, source_rect.height)
    key = (id(source), rect_key, tuple(destination_size))
    cached = cache.get(key)
    if cached is not None:
        return cached

    scaled = pygame.transform.scale(source.subsurface(source_rect), destination_size)
    if len(cache) >= _VIEWPORT_SCALE_CACHE_LIMIT:
        # Camera movement produces a stream of one-use rectangles.  Dropping
        # the tiny cache wholesale is predictable and bounds retained VRAM.
        cache.clear()
    cache[key] = scaled
    return scaled


def clear_viewport_scale_cache(map_screen):
    """Invalidate derived map pixels after an explicit visual-layer change."""
    cache = map_screen._viewport_scale_cache
    if cache is not None:
        cache.clear()


def draw_map_background(map_screen, surface, ocean_color):
    """Anchor the sky and its water reflection to the camera's map horizon."""
    surface.fill(ocean_color)
    camera = map_screen.camera
    checkerboard_scale = camera.zoom * MAP_CHECKERBOARD_SCALE
    horizon = map_screen.top_ui_height - camera.pos.y * camera.zoom * camera.tilt_factor
    camera_x = camera.pos.x
    if map_screen.world.loop_map and map_screen.world.map_w:
        camera_x %= map_screen.world.map_w
    origin = (-camera_x * camera.zoom, horizon)
    tile = ui_bars.get_checkerboard_tile(menu.MENU_CHECKERBOARD_COLOR)
    old_clip = surface.get_clip()
    viewport = pygame.Rect(0, map_screen.top_ui_height, surface.get_width(),
                           max(0, surface.get_height() - map_screen.total_ui_h))
    try:
        sky_rect = pygame.Rect(0, viewport.top, viewport.width, max(0, horizon - viewport.top))
        surface.set_clip(old_clip.clip(viewport).clip(sky_rect))
        if surface.get_clip().height:
            sky_height = max(1, surface.get_height(), horizon - viewport.top)
            background_height = max(1, round(sky_height / menu.MENU_WATERLINE_RATIO))
            sky = menu._menu_background((surface.get_width(), background_height), *menu._menu_gradient_colors())
            surface.blit(sky, (0, horizon - round(background_height * menu.MENU_WATERLINE_RATIO)))
            if menu.MENU_CHECKERBOARD_OPACITY > 0:
                overlay = menu._menu_checkerboard_overlay(tile, menu.MENU_CHECKERBOARD_OPACITY)
                map_screen.draw_checkerboard_background(
                    surface, menu.MENU_CHECKERBOARD_COLOR, tile=overlay, origin=origin,
                    scroll_x_scale=camera.zoom, scroll_y_scale=camera.zoom,
                    tile_scale=(checkerboard_scale, checkerboard_scale))

        water_top = max(viewport.top, horizon)
        water_rect = pygame.Rect(0, water_top, viewport.width, max(0, viewport.bottom - water_top))
        surface.set_clip(old_clip.clip(viewport).clip(water_rect))
        if c.CHECKERBOARD_WATER and surface.get_clip().height:
            water_base = ui_bars.get_checkerboard_tile(ocean_color)
            reflected = menu._menu_checkerboard_overlay(water_base, 255, True)
            water_height = max(1.0, reflected.get_height() * checkerboard_scale * camera.tilt_factor)
            reflection_scale = water_height / max(1.0, tile.get_height() * checkerboard_scale)
            map_screen.draw_checkerboard_background(
                surface, ocean_color, tile=reflected, origin=origin,
                reflection_y=horizon, reflection_scale=reflection_scale,
                scroll_x_scale=camera.zoom, scroll_y_scale=camera.zoom,
                tile_scale=(checkerboard_scale, checkerboard_scale * camera.tilt_factor))
    finally:
        surface.set_clip(old_clip)


def draw_map_screen(map_screen, surface):
    # --- HOTSEAT MULTIPLAYER OVERRIDE ---
    if map_screen.show_player_ready_screen:
        surface.fill((10, 10, 15)) # Deep black/blue
        
        font = fonts.get("title")
        display_name = map_screen.world.nation_data.get(map_screen.session.player_country, {}).get("name", map_screen.session.player_country)
        txt = font.render(f"Player {map_screen.session.current_player_index + 1} ({display_name}) Ready?", True, (255, 255, 255))
        surface.blit(txt, txt.get_rect(center=(surface.get_width()//2, surface.get_height()//2 - 50)))

        btn_font = fonts.get("heading2")
        btn_txt = btn_font.render("Click here to start turn", True, (150, 255, 150))
        map_screen.ready_btn_rect = btn_txt.get_rect(center=(surface.get_width()//2, surface.get_height()//2 + 50))
        surface.blit(btn_txt, map_screen.ready_btn_rect)
        
        return # Skip drawing the map and UI completely!

    # --- MULTI-TURN RENDER SKIP OPTIMIZATION ---
    if map_screen.session.progress["multi_turns"].total > 0 and map_screen.session.progress["multi_turns"].completed < map_screen.session.progress["multi_turns"].total:
        surface.fill((10, 10, 15))
        turn_progress.draw_turn_loading_screen(map_screen, surface)
        return
        
    # --- LAYER 1: THE BASE MAP ---
    current_base = map_screen.active_map

    vw = surface.get_width() / map_screen.camera.zoom
    vh = (surface.get_height() - map_screen.total_ui_h) / (map_screen.camera.zoom * map_screen.camera.tilt_factor)
    
    x1_world = map_screen.camera.pos.x
    y1_world = map_screen.camera.pos.y

    # A looping map is continuous horizontally. Camera input normally keeps
    # this in range, but direct screen handoffs can draw before that update;
    # render the equivalent wrapped position instead of asking subsurface()
    # for pixels outside the source map.
    if map_screen.world.loop_map and map_screen.world.map_w:
        x1_world %= map_screen.world.map_w
    
    # --- NEW: Extract negative Y for screen offset and skybox ---
    render_y_offset = 0
    if y1_world < 0:
        render_y_offset = -y1_world * map_screen.camera.zoom * map_screen.camera.tilt_factor
        vh += y1_world # Shrink the required source height since the top is sky
        y1_world = 0

    x1, y1 = int(x1_world), int(y1_world)
    
    if map_screen.world.loop_map:
        w1 = int(min(vw, map_screen.world.map_w - x1))
        h1 = int(min(vh, map_screen.world.map_h - y1))
        if w1 > 0 and h1 > 0:
            # Base Map
            source_rect = pygame.Rect(x1, y1, w1, h1)
            scaled_w1 = int(w1*map_screen.camera.zoom)
            scaled_h1 = int(h1*map_screen.camera.zoom*map_screen.camera.tilt_factor)
            surface.blit(_scaled_map_region(map_screen, current_base, source_rect,
                                             (scaled_w1, scaled_h1)),
                         (0, map_screen.top_ui_height + int(render_y_offset)))
            
            # Fog Map
            if map_screen.fog_map:
                surface.blit(_scaled_map_region(map_screen, map_screen.fog_map,
                                                 source_rect, (scaled_w1, scaled_h1)),
                             (0, map_screen.top_ui_height + int(render_y_offset)))
                
        if w1 < vw and h1 > 0:
            # Clamp to map_w: on a very wide/ultrawide viewport (e.g. the
            # borderless-fullscreen fallback in main.toggle_fullscreen uses
            # the monitor's native resolution, which can be much wider than
            # the design resolution min_zoom was calibrated against), vw can
            # exceed 2x the map width. This code only draws one wrap-around
            # copy, so anything beyond a full extra map-width would ask
            # subsurface() for pixels past current_base's actual edge.
            wrap_w = min(int(vw - w1), map_screen.world.map_w)
            if wrap_w > 0:
                scaled_wrap_w = int(wrap_w*map_screen.camera.zoom)
                scaled_h1 = int(h1*map_screen.camera.zoom*map_screen.camera.tilt_factor)
                
                # Base Map
                wrap_rect = pygame.Rect(0, y1, wrap_w, h1)
                surface.blit(_scaled_map_region(map_screen, current_base, wrap_rect,
                                                 (scaled_wrap_w, scaled_h1)),
                             (int(w1*map_screen.camera.zoom),
                              map_screen.top_ui_height + int(render_y_offset)))
                
                # Fog Map
                if map_screen.fog_map:
                    surface.blit(_scaled_map_region(map_screen, map_screen.fog_map,
                                                     wrap_rect, (scaled_wrap_w, scaled_h1)),
                                 (int(w1*map_screen.camera.zoom),
                                  map_screen.top_ui_height + int(render_y_offset)))
    else:
        src_rect = pygame.Rect(x1, y1, int(vw), int(vh))
        clipped = src_rect.clip(current_base.get_rect())
        if clipped.width > 0 and clipped.height > 0:
            scaled_w = int(clipped.width*map_screen.camera.zoom)
            scaled_h = int(clipped.height*map_screen.camera.zoom*map_screen.camera.tilt_factor)
            # ``clipped`` may begin to the right of ``src_rect`` when a
            # bounded camera reaches its negative left limit.  Retain that
            # difference when drawing: map x=0 then appears beside the left
            # UI bar, while the newly exposed area keeps the ocean background.
            render_x_offset = int((clipped.x - x1_world) * map_screen.camera.zoom)
            render_position = (render_x_offset, map_screen.top_ui_height + int(render_y_offset))
            
            # Base Map
            surface.blit(_scaled_map_region(map_screen, current_base, clipped,
                                             (scaled_w, scaled_h)), render_position)
            
            # Fog Map
            if map_screen.fog_map:
                surface.blit(_scaled_map_region(map_screen, map_screen.fog_map,
                                                 clipped, (scaled_w, scaled_h)), render_position)

    # --- CPU BOTTLENECK OPTIMIZATION ---
    # Pygame's transform functions (scale, rotate, tilt) are extremely heavy.
    # If we render thousands of units, arrows, and buildings at 60 FPS while the AI is thinking,
    # the Python GIL chokes the background thread and makes turn processing take forever!
    # By short-circuiting the render loop here, we save massive amounts of CPU time.
    if map_screen.session.ai_is_thinking or map_screen.session.is_refreshing or map_screen.session.is_saving:
        if map_screen.session.is_saving:
            turn_progress.draw_simple_refresh_bar(surface, map_screen.session.loading_status_text, map_screen.session.progress["save"].completed, map_screen.session.progress["save"].total)
        else:
            turn_progress.draw_turn_loading_screen(map_screen, surface)
        ui_bars.draw_ui_bars(map_screen, surface)
        if not map_screen.session.selection_mode:
            top_bar_text.draw_top_text(map_screen, surface, show_country=False)
        return

    # --- LAYER 2: SELECTION & HOVER ---
    # A selected province opens a transparent menu window over the map. Keep
    # the normal hover glow in that visible window so another tile still has
    # clear feedback before the player clicks it.
    if map_screen.hovered_province:
        hover_renderer.draw_hover_glow(map_screen, surface)

    # --- LAYER 3: OVERLAYS (Units & Movement Arrows) ---
    # Keep the bubble records while the arrows are painted.  The bubbles are
    # blitted after this loop so an arrow ending at a fight cannot cover it.
    # Unit-icon drawing publishes hitboxes for map-level selection.  Rebuild
    # them every frame so zoom, tilt, fog, and stacked owner order stay exact.
    map_screen.unit_stack_hitboxes = []
    map_screen.unit_hover_hitboxes = []
    combat_records = overlay_renderer.draw_overlay_content(
        map_screen, surface, draw_combat=False)
    
    if map_screen.secondary_mode == "UNITS":
        # The overlay rebuilds this transient set every frame.  Lightweight
        # screen doubles used by isolated render tests may not have drawn that
        # layer, in which case no unit is compacted.
        compacted_units = map_screen.compact_army_unit_object_ids
        unit_index = overlay_renderer._unit_render_index(map_screen)
        for province in unit_index.occupied_provinces:
            for unit in unit_index.view_units_by_province[id(province)]:
                if id(unit) in compacted_units:
                    continue
                order = unit.get("order")
                if not order:
                    continue

                owner = unit.get("owner")

                # Only show the arrows for the CURRENT player taking their turn!
                is_current_player_unit = (owner == map_screen.session.player_country)

                # Hide the arrows if it's not the current player's unit, the player isn't spectating,
                # and the game isn't actively resolving AI/global turns.
                if not queries.can_view_unit_orders(unit, map_screen.session.player_country,
                                                    map_screen.session.viewing_ai_moves):
                    continue

                # --- NEW: Tell the renderer to bypass Fog of War if the player owns this specific unit ---
                # Fix for tactical mode: only force visible if it's the specific tactical unit
                is_tactical = map_screen.session.tactical_mode and map_screen.session.player_unit
                force_vis = (unit is map_screen.session.player_unit) if is_tactical else is_current_player_unit

                if order.get("type") == "BOMBARD":
                    target_id = order.get("target_id")
                    if target_id is not None:
                        bomb_range = queries.get_bombardment_range(unit.get("type", ""), context=map_screen)
                        overlay_renderer.draw_bombardment_arrow(
                            surface, map_screen, province, target_id, bomb_range,
                            force_visible=force_vis)

                elif order.get("type") in queries.AIR_TARGET_MISSION_TYPES.values():
                    target_id = order.get("target_id")
                    if target_id is not None:
                        overlay_renderer.draw_split_movement_path(surface, map_screen, province,
                            [target_id], 1, map_screen.nation_colors.get(owner, (255, 255, 0)),
                            force_visible=force_vis)
                elif order.get("type") == "MOVE":
                    path = order.get("path", [])
                    if path:
                        speed = queries.presentation_move_speed(map_screen, unit)

                        # If we are resolving global turns (viewing_ai_moves), hide future queued moves
                        # by truncating the path to only what happens this turn to prevent hotseat leaks
                        if map_screen.session.viewing_ai_moves:
                            path = path[:speed]
                            if not path:
                                continue

                        # Dynamically pull the color of the unit's owner (fallback to yellow)
                        owner_color = map_screen.nation_colors.get(
                            unit.get("owner", "Unclaimed"), (255, 255, 0))

                        overlay_renderer.draw_split_movement_path(surface, map_screen, province, path, speed, owner_color, force_visible=force_vis)

    if map_screen.secondary_mode == "UNITS":
        overlay_renderer.draw_midpoint_bounces(map_screen, surface)
        overlay_renderer.draw_combat_bubbles(map_screen, surface, combat_records)

    # --- LAYER 3.5: COUNTRY NAMES ---
    country_names.draw_country_names(map_screen, surface)
    
    # --- LAYER 3.8: PROVINCE MENU OVERLAYS ---
    if map_screen.selected_province:
        if map_screen.session.selection_mode:
            # Use the transparent black for country selection confirmation
            # Only the map area is dimmed here, not the UI bars, so this is a
            # rect panel rather than draw_fullscreen_overlay.
            map_area = pygame.Rect(0, map_screen.top_ui_height, surface.get_width(),
                                   surface.get_height() - map_screen.total_ui_h)
            ui_bars.draw_translucent_panel(surface, map_area, (0, 0, 0, 160))
        else:
            # Use the custom transparent PNG for the actual province menu
            # Pass the backgrounds directory to the image loader!
            province_bg = ui_bars.get_province_menu_background(surface.get_size())
            surface.blit(province_bg, (0, 0))
            
        province_select.draw_province_select(map_screen, surface)

    # --- LAYER 4: UI BARS & HUD ---
    ui_bars.draw_ui_bars(map_screen, surface)
    
    if not map_screen.session.selection_mode:
        # Call our clean, separated functions instead!
        flag_renderer.draw_flag(map_screen, surface)
        top_bar_text.draw_top_text(map_screen, surface)
        resource_hud.draw_bottom_text(map_screen, surface)
        
        # Note: Sidebar info and minimap logic goes below here just like before
        if map_screen.selected_province: 
            sidebar_info.draw_sidebar_info(map_screen, surface)
            sidebar_info.draw_owner_portrait(map_screen, surface)
            unit_info_popup.draw_unit_info(map_screen, surface)
            
            # Always draw the queue! (Fog of War handles hiding contents)
            # if self.selected_province.get("owner") == self.player_country or self.player_country == "Spectator":
            recruit_ui.draw_map_queue_overlay(surface, map_screen.selected_province, map_screen)

        hide_mini = map_screen.hide_minimap or map_screen.selected_province
        if not hide_mini:
            minimap.draw_minimap(map_screen, surface, surface.get_width(), surface.get_height())

    # --- LAYER 5: SELECTION MODE ---
    else:
        if map_screen.pending_selection:
            disp_name = map_screen.world.nation_data.get(map_screen.pending_selection, {}).get("name", map_screen.pending_selection)
            
            # Contextual prompt formatting for Tactical Mode
            if map_screen.session.tactical_mode and getattr(map_screen, 'pending_unit', None):
                prompt_txt = f"Play as {queries.get_unit_display_name(map_screen.pending_unit.get('type'), context=map_screen)} ({disp_name})?"
            else:
                prompt_txt = f"Play as {disp_name}?"
        else:
            if map_screen.session.tactical_mode:
                prompt_txt = "Select a Unit to Control"
            else:
                prompt_txt = "Select a Country to Play As"
            
        big_font = fonts.get("title")
        txt = big_font.render(prompt_txt, True, (255, 255, 255))
        bg_rect = txt.get_rect(center=(surface.get_width()//2, 50))
        pygame.draw.rect(surface, (0, 0, 0, 180), bg_rect.inflate(20, 10))
        surface.blit(txt, bg_rect)

        # Game rules selected before confirming a country.
        if not map_screen.pending_selection:
            has_events = queries.scenario_has_scripted_events(map_screen.world.nation_data)
            start_y = c.SCREEN_HEIGHT - 40
            scripted = queries.get_scenario_flag("use_scripted_events", c.DEFAULT_USE_SCRIPTED_EVENTS,
                                                 map_screen.world.scenario_settings)
            text = (f"Scripted Events {'Enabled' if scripted else 'Disabled'}" if has_events
                    else "No Scripted Events Detected")
            map_screen.se_checkbox_rect = _draw_setup_checkbox(surface, text, start_y, available=has_events, enabled=scripted)
            has_trees = focus_trees.has_trees(map_screen.world)
            enabled = focus_trees.enabled(map_screen.world)
            text = f"Focus Trees {'Enabled' if enabled else 'Disabled'}" if has_trees else "No Focus Trees Detected"
            map_screen.focus_checkbox_rect = _draw_setup_checkbox(surface, text, start_y - 34,
                                                                  available=has_trees, enabled=enabled)

        if map_screen.pending_selection:
            box_rect = pygame.Rect(0, 0, 400, 200)
            box_rect.center = (surface.get_width()//2, surface.get_height()//2)

            disp_name = map_screen.world.nation_data.get(map_screen.pending_selection, {}).get("name", map_screen.pending_selection)
            # Contextual instructions for Tactical Mode
            if map_screen.session.tactical_mode and getattr(map_screen, 'pending_unit', None):
                instr_txt = f"Start Game as {queries.get_unit_display_name(map_screen.pending_unit.get('type'), context=map_screen)}?"
            else:
                instr_txt = f"Start Game as {disp_name}?"

            # Published for screens/game/map_input.py to hit-test -- see draw_confirm_prompt.
            style = ui_bars.MAP_CONFIRM_STYLES["country"]
            map_screen.confirm_rect, map_screen.cancel_rect = ui_bars.draw_confirm_prompt(
                surface, box_rect, instr_txt, overlay_alpha=100,
                bg=style["color"], gradient_strength=style["gradient_strength"])

    # --- LAYER 6: FEEDBACK & TOOLTIPS ---
    show_hover = (not map_screen.selected_province
                  or (not map_screen.session.selection_mode
                      and (map_screen.secondary_mode == "ECONOMY" or map_screen.base_layer == "RELATIONS")))
    if show_hover and not map_screen.hide_tooltip:
        tooltip.draw_tooltip(map_screen, surface)
        
    # --- LAYER 7: EXIT CONFIRMATION MODAL ---
    if map_screen.show_exit_confirmation:
        box_rect = pygame.Rect(0, 0, 450, 200)
        box_rect.center = (surface.get_width() // 2, surface.get_height() // 2)

        # Published rather than recomputed by the click handler. These used to be
        # written out again in screens/game/map_input.py in a different coordinate
        # frame (centre-relative rather than box-relative); the two agreed only
        # because the box happened to be 200 tall, so resizing it here would
        # have silently moved the buttons out from under their own hitboxes.
        style = ui_bars.MAP_CONFIRM_STYLES["exit"]
        map_screen.exit_yes_rect, map_screen.exit_no_rect = ui_bars.draw_confirm_prompt(
            surface, box_rect, "Quit to Main Menu?", "Unsaved progress will be lost.",
            yes_label="EXIT", no_label="STAY",
            yes_color=(150, 0, 0), no_color=(0, 150, 0), hover=True,
            bg=style["color"], gradient_strength=style["gradient_strength"])
    
def draw_badges(map_screen, surface):
    """Draws notification badges on top of buttons after the main UI renders."""
    if not map_screen.session.selection_mode and not map_screen.hide_raised_rect:
        # These are derived game-state queries, so keep the answers alongside
        # the other planning presentation caches instead of asking them again
        # after every frame's map blits.
        revision = map_screen._presentation_cache_revision
        cache_key = (revision, map_screen.session.player_country)
        cached = map_screen._badge_state_cache
        if cached is not None and cached[0] == cache_key:
            (unread_msgs, free_research, incoming_claims,
             leadership_contested, politics_arrow) = cached[1]
        else:
            unread_msgs = queries.get_unread_message_count(
                map_screen.session.player_country, map_screen.world.nation_data)
            free_research = queries.has_free_research_slots(
                map_screen.session.player_country, map_screen.world.nation_data)
            incoming_claims = queries.get_incoming_justifications_count(
                map_screen.session.player_country, map_screen.world.nation_data,
                map_screen.world.id_to_province)
            # Everyone in the faction sees this, not only the leader and not
            # only the challenger: a handover changes who negotiates for the
            # bloc and who can put your provinces on the table.
            my_faction = queries.get_country_faction(map_screen.session.player_country, map_screen.world.nation_data)
            leadership_contested = bool(
                faction_leadership.contenders(map_screen.world.nation_data, my_faction))
            politics_arrow = (POLITICS_DRIFT_BADGE if any(
                politics.axis_drift(map_screen.world.nation_data, map_screen.session.player_country, axis["id"])
                for axis in politics.AXES) else None)
            map_screen._badge_state_cache = (
                cache_key, (unread_msgs, free_research, incoming_claims,
                            leadership_contested, politics_arrow))

        def draw_badge(btn, text):
            if not btn.visible: return
            ui_elements.draw_notification_badge(surface, btn.rect, str(text))

        # Draw the badges on the respective buttons
        if unread_msgs > 0:
            draw_badge(map_screen.btn_gp_msgs, unread_msgs)

        if free_research:
            draw_badge(map_screen.btn_gp_rd, "!")

        if leadership_contested:
            draw_badge(map_screen.btn_gp_faction, "!")

        if incoming_claims > 0:
            draw_badge(map_screen.btn_gp_claims, incoming_claims)

        if politics_arrow:
            draw_badge(map_screen.btn_gp_politics, politics_arrow)
