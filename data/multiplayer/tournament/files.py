
# Keep presentation imports local so tournament file operations do not initialize UI support.

import concurrent.futures
import shutil

from data.state_access import world_for, session_for
from data.session_state import TOURNAMENT
import os
import json
import hashlib
import hmac
import base64
import binascii
import secrets
import gzip
import tempfile
import zlib
import pygame
import data.constants as c
import mod_loader
from data import migrations, queries
from data.map import history_io, load_map
from data.number_utils import format_size
from data.platform import sync_persisted_dir

from map_logic.actions.player_actions import collect_map_commands, PlayerActions
from map_logic.ai.ai_personality import LLM_BEHAVIOR_FIELD, normalize_llm_behavior
from map_logic.diplomacy.diplomacy_messages import LLM_REPLY_DIAGNOSTICS_FIELD


TOURNAMENT_GZIP_LEVEL = 6
# Random bytes in a generated player key. Every player receives the key index
# table, so a key must be too long to guess.
PLAYER_KEY_BYTES = 16
# Limits for untrusted files. A move carries player input, like a real-time
# guest frame (MAX_GUEST_FRAME_BYTES). A tournament file carries the whole map
# twice, compressed, and the record limit applies to one decrypted record.
# A file over a limit asks the player or host, who can then load it anyway.
MAX_TOURNAMENT_FILE_BYTES = 64 * 1024 * 1024
MAX_TOURNAMENT_RECORD_BYTES = 128 * 1024 * 1024
MAX_MOVE_FILE_BYTES = 8 * 1024 * 1024
MAX_MOVE_RECORD_BYTES = 32 * 1024 * 1024
TOURNAMENT_IMAGE_NAMES = {"terrain.png", "id_map.png", "political.png", "cores.png"}
KEY_SALT_FIELD = "key_salt"
HOST_MAC_FIELD = "host_mac"

def active_owners_of(context):
    """Every country entitled to a tournament move right now.

    This includes faction-backed governments in exile: their units and
    diplomatic choices are still authoritative player state even while they
    hold no province. Empty when there is no map loaded, which callers read as
    "no filter".
    """
    world_state = world_for(context)
    if not context.world.map_data:
        return set()
    return queries.get_politically_active_countries(
        world_state.map_data, context.world.nation_data)


def run_with_progress(jobs, worker, caption, on_result):
    """Runs `worker` over `jobs` in a thread pool, drawing the loading bar.

    Both the key-encryption pass and the move-decryption pass drove their own
    identical copy of this loop, down to the pygame.event.pump() that keeps the
    window responsive while the pool works.
    """
    # Local import: tournament files stay importable without the UI (headless hosts).
    from ui.panels import turn_progress 
    surface = pygame.display.get_surface()
    total = len(jobs)
    completed = 0

    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = [executor.submit(worker, job) for job in jobs]
        for future in concurrent.futures.as_completed(futures):
            pygame.event.pump()
            result = future.result()
            if result:
                on_result(result)
            completed += 1
            if surface and total > 0:
                turn_progress.draw_simple_refresh_bar(surface, caption, completed, total)
                pygame.display.flip()


def new_player_key():
    """Return a new tournament player key."""
    return secrets.token_hex(PLAYER_KEY_BYTES)


def tournament_salt(session_key, purpose):
    """Return a public salt that stays the same for all exports of one tournament.

    The session key does not change during a tournament, so a host that opens the
    tournament again can reuse its cached key indexes. ``purpose`` keeps the salts
    separate: a key index is public, so the host's MAC key must never equal it.
    """
    return hashlib.sha256(f"GD5 tournament {purpose}\0{session_key}".encode('utf-8')).digest()[:16]


def read_key_salt(payload):
    """Return the key salt of a tournament payload, or None for a file from an older release.

    Raise ValueError when the salt is malformed.
    """
    encoded = payload.get(KEY_SALT_FIELD)
    if encoded is None:
        return None
    if not isinstance(encoded, str):
        raise ValueError("The key salt is not text.")
    return base64.urlsafe_b64decode(encoded.encode('ascii'))


def key_index(key, key_salt):
    """Return the verification-table index of a key.

    Every player receives the table. A salted, slow derivation stops a player
    from testing guesses for other player keys or the master key at hash speed.
    Files from older releases have no salt and use their SHA-256 index.
    """
    if key_salt is None:
        return migrations.legacy_key_index(key)
    return generate_fernet_key_from_password(key, key_salt).decode('ascii')


def host_mac(payload, master_key, session_key):
    """Return the host's MAC over all other fields of a tournament payload.

    Players hold the session key, so only a secret from the master key can show
    that the host wrote the file. Only the host can check this MAC.
    """
    mac_key = generate_fernet_key_from_password(master_key, tournament_salt(session_key, "host MAC"))
    fields = {name: value for name, value in payload.items() if name != HOST_MAC_FIELD}
    message = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode('utf-8')
    return hmac.new(mac_key, message, hashlib.sha256).hexdigest()


def is_reserved_tournament_key(key):
    """Whether a host key collides with the public tournament spectator key."""
    return isinstance(key, str) and key.strip().casefold() == c.TOURNAMENT_SPECTATOR_KEY.casefold()

def generate_fernet_key_from_password(password, salt):
    derived_key = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt,
        200_000
    )
    return base64.urlsafe_b64encode(derived_key)

def encrypt_dict(data_dict, password, *, compress=False):
    # Native encryption is optional at startup; pygbag cannot import cryptography.
    from cryptography.fernet import Fernet

    salt = secrets.token_bytes(16)
    key = generate_fernet_key_from_password(password, salt)
    f = Fernet(key)
    json_bytes = history_io.dump_compact_text(data_dict).encode('utf-8')
    if compress:
        # Compress plaintext. Encrypted bytes cannot compress effectively.
        compressed = gzip.compress(json_bytes, compresslevel=TOURNAMENT_GZIP_LEVEL, mtime=0)
        if len(compressed) < len(json_bytes):
            json_bytes = compressed
    encrypted_token = f.encrypt(json_bytes).decode('utf-8')
    salt_b64 = base64.urlsafe_b64encode(salt).decode('utf-8')
    return f"{salt_b64}:{encrypted_token}"

def decrypt_dict(encrypted_str, password, max_bytes=MAX_TOURNAMENT_RECORD_BYTES):
    """Return the decrypted record, or None for a wrong key or malformed data.

    A record over max_bytes raises migrations.PayloadTooLargeError, so the caller can ask
    the player. max_bytes=None removes the limit.
    """
    # Keep the optional encryption dependency out of shared map/UI imports.
    from cryptography.fernet import Fernet, InvalidToken

    try:
        salt_b64, encrypted_token = encrypted_str.split(":", 1)
        salt = base64.urlsafe_b64decode(salt_b64.encode('utf-8'))
    except (AttributeError, ValueError, binascii.Error):
        # A move/tournament file is untrusted input.  Deliberately reject only
        # malformed encoded data; programming errors must remain visible.
        return None

    key = generate_fernet_key_from_password(password, salt)
    try:
        f = Fernet(key)
        json_bytes = f.decrypt(encrypted_token.encode('utf-8'))
        return migrations.decode_saved_json(json_bytes, max_bytes)
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, OSError, EOFError, zlib.error,
            RecursionError):
        # Bad ciphertext, non-JSON plaintext, and too deeply nested JSON are malformed player data.
        return None

def strip_sensitive_data_for_viewer(context, viewer):
    """Hide in place what one tournament viewer may not see.

    A player sees their own country's view. The tournament spectator
    (c.TOURNAMENT_SPECTATOR) sees what a viewer without a country sees. The
    loaded map keeps the state a real-time client would receive:
    queries.player_snapshot_projection filters it, and the shared snapshot
    applier replaces the map's state with the result.
    """
    session_state = session_for(context)
    session_state.mode = TOURNAMENT
    session_state.player_country = viewer
    session_state.active_players = [viewer]
    session_state.current_player_index = 0
    snapshot = queries.player_snapshot_projection(context, queries.build_save_dict(context), viewer,
                                                  player_supply=getattr(context, "player_supply_projection", None))
    load_map.apply_authoritative_snapshot(context, snapshot)


def build_tournament_spectator_save(context, save_dict):
    """Return the public, fog-limited projection stored for spectators.

    The spectator key must never disclose the session key that decrypts the
    host's complete snapshot. This companion save is the same projection a
    viewer without a country receives, encrypted with the public spectator key.
    """
    spectator_save = queries.player_snapshot_projection(context, save_dict, c.TOURNAMENT_SPECTATOR)
    spectator_save["active_players"] = [c.TOURNAMENT_SPECTATOR]
    spectator_save["current_player_index"] = 0
    return spectator_save

def write_host_keys(context, keys_dict, output_dir=None):
    if output_dir is None:
        output_dir = c.TOURNAMENT_SAVES_DIR
    os.makedirs(output_dir, exist_ok=True)
    
    all_keys_path = os.path.join(output_dir, "ALL_Host_Keys.txt")
    keys_path = os.path.join(output_dir, "Host_Keys.txt")
    
    active_owners = active_owners_of(context)
    nation_data = context.world.nation_data
    
    with open(all_keys_path, 'w') as f:
        f.write("Every key for every possible country:\n\n")
        for country_id, key in keys_dict.items():
            name = queries.get_country_display_name(country_id, nation_data)
            f.write(f"{name} (ID {country_id}): {key}\n")
        f.write("\nTournament Spectator (fog-limited): "
                f"{c.TOURNAMENT_SPECTATOR_KEY}\n")
            
    with open(keys_path, 'w') as f:
        f.write("Distribute these keys to your players:\n\n")
        for country_id, key in keys_dict.items():
            if country_id in active_owners:
                name = queries.get_country_display_name(country_id, nation_data)
                f.write(f"{name} (ID {country_id}): {key}\n")
        f.write("\nTournament Spectator (fog-limited): "
                f"{c.TOURNAMENT_SPECTATOR_KEY}\n")

    # Web only: mirror the whole tournament_saves tree into IndexedDB so it
    # survives closing the tab (output_dir is always somewhere under this
    # root). No-op on desktop.
    sync_persisted_dir(c.TOURNAMENT_SAVES_DIR)

    return keys_path, all_keys_path

def _replace_lost_keys(context, keys_dict):
    """Give each country on the regeneration list a new key. Return {country id: (name, key)}."""
    regenerated_keys = {}
    for country_id in list(context.session.multiplayer_pending_key_regen or ()):
        new_key = new_player_key()
        keys_dict[country_id] = new_key
        context.session.multiplayer_keys_dict[country_id] = new_key
        regenerated_keys[country_id] = (queries.get_country_display_name(country_id, context.world.nation_data), new_key)
    if regenerated_keys:
        context.session.multiplayer_pending_key_regen.clear()
    return regenerated_keys


def _take_private_records(save_dict):
    """Remove from the snapshot what only the host or one country can see. Return {field: {country id: record}}.

    All player keys share the main snapshot. The host and each owner get these records separately.
    """
    records = {field: {} for field in ("peace_choices", "focus_progress", LLM_BEHAVIOR_FIELD, LLM_REPLY_DIAGNOSTICS_FIELD)}
    for country_id, country in save_dict["nation_data"].items():
        if not (country.get("peace_choices") or country.get("focus_progress")
                or LLM_BEHAVIOR_FIELD in country or LLM_REPLY_DIAGNOSTICS_FIELD in country):
            continue
        public = save_dict["nation_data"][country_id] = dict(country)
        for field in ("peace_choices", "focus_progress"):
            if public.get(field):
                records[field][country_id] = public.pop(field)
        text = normalize_llm_behavior(public.pop(LLM_BEHAVIOR_FIELD, None))
        if text:
            records[LLM_BEHAVIOR_FIELD][country_id] = text
        diagnostics = public.pop(LLM_REPLY_DIAGNOSTICS_FIELD, None)
        if isinstance(diagnostics, dict) and diagnostics:
            records[LLM_REPLY_DIAGNOSTICS_FIELD][country_id] = diagnostics
    return records


def _encoded_map_images(context):
    """The map's pictures as base64 PNG text, by file name."""
    images = {}
    os.makedirs(c.TOURNAMENT_SAVES_DIR, exist_ok=True)
    folder = tempfile.mkdtemp(prefix="temp_img_export_", dir=c.TOURNAMENT_SAVES_DIR)
    try:
        for name, attribute in (("terrain.png", "terrain_map"), ("id_map.png", "id_map")):
            surface = getattr(context, attribute, None)
            if surface:
                path = os.path.join(folder, name)
                pygame.image.save(surface, path)
                with open(path, "rb") as f:
                    images[name] = base64.b64encode(f.read()).decode('utf-8')
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return images


def _player_entries(context, keys_dict, session_key, key_salt):
    """The verification table entry of each player key. Entries of unchanged keys come from the cache."""
    cache = context.session.multiplayer_player_enc_cache
    active_owners = active_owners_of(context)
    keys = {country_id: key for country_id, key in keys_dict.items() if key and (not active_owners or country_id in active_owners)}

    def encrypt_player(task):
        country_id, key = task
        return country_id, (key, key_index(key, key_salt), encrypt_dict({"sk": session_key}, key))

    def record(result):
        country_id, cached = result
        cache[country_id] = cached

    tasks = [(country_id, key) for country_id, key in keys.items() if not cache.get(country_id) or cache[country_id][0] != key]
    if tasks:
        run_with_progress(tasks, encrypt_player, "Encrypting Player Keys...", record)
    return {cache[country_id][1]: {"role": "PLAYER", "country_id": country_id, "enc_session": cache[country_id][2]} for country_id in cache if country_id in keys}


def _add_owner_records(context, entry, key, records, supply):
    """Add what only this player can see to the player's table entry."""
    country_id = entry["country_id"]
    for field in ("peace_choices", "focus_progress"):
        if country_id in records[field]:
            entry[f"enc_{field}"] = encrypt_dict(records[field][country_id], key)
    world_state = world_for(context)
    summary = supply.player_summary(country_id, queries.viewer_visible_provinces(world_state, country_id))
    if summary:
        entry["enc_player_supply"] = encrypt_dict(summary, key, compress=True)


def export_tournament(context, file_path, master_key, keys_dict):
    """
    keys_dict maps Country_ID -> Country_Key
    """
    world_state = world_for(context)
    if is_reserved_tournament_key(master_key):
        raise ValueError("'Spectator' is reserved for tournament spectator access and cannot be a Master Key.")

    output_dir = os.path.dirname(file_path)
    os.makedirs(output_dir, exist_ok=True)

    regenerated_keys = _replace_lost_keys(context, keys_dict)
    keys_path, all_keys_path = write_host_keys(context, keys_dict, output_dir=output_dir)
    if regenerated_keys:
        turn = world_state.time_manager.total_turns
        regen_keys_path = os.path.join(output_dir, f"Turn_{turn}_Regenerated_Keys.txt")
        with open(regen_keys_path, 'w') as f:
            f.write(f"Regenerated keys for Turn {turn}:\n\n")
            for country_id, (name, new_key) in regenerated_keys.items():
                f.write(f"{name} (ID {country_id}): {new_key}\n")

    queries.scrub_default_images(world_state.nation_data)
    queries.ensure_unit_ids(world_state.map_data)
    save_dict = queries.build_save_dict(context)
    # Mod code can store anything here, including data that players must not see. Only games with mods have it.
    mod_data = {"mod_data": save_dict.pop("mod_data")} if "mod_data" in save_dict else {}
    private_records = _take_private_records(save_dict)

    # Embed the raw geometry so the tournament file is self-contained
    save_dict["_raw_map_data"] = queries.build_map_geometry_save(
        world_state.raw_json_data, save_dict["provinces"])
    save_dict["_images"] = _encoded_map_images(context)

    session_key = context.session.multiplayer_session_key
    if not session_key:
        session_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode('utf-8')
        context.session.multiplayer_session_key = session_key
    key_salt = tournament_salt(session_key, "key index")

    player_entries = _player_entries(context, keys_dict, session_key, key_salt)
    supply = queries.SupplySnapshot(context)
    for entry in player_entries.values():
        _add_owner_records(context, entry, keys_dict[entry["country_id"]], private_records, supply)
    verification_table = {
        key_index(master_key, key_salt): {
            "role": "HOST",
            "enc_session": encrypt_dict({"sk": session_key, "keys_dict": keys_dict, **private_records, **mod_data}, master_key)
        },
        key_index(c.TOURNAMENT_SPECTATOR_KEY, key_salt): {
            "role": c.TOURNAMENT_SPECTATOR_ROLE,
            # Deliberately lacks ``sk``: the public spectator key can decrypt
            # only ``spectator_game_data``, never the host's game session.
            "enc_session": encrypt_dict({"role": c.TOURNAMENT_SPECTATOR_ROLE},
                                          c.TOURNAMENT_SPECTATOR_KEY)
        },
        **player_entries,
    }

    payload = {
        KEY_SALT_FIELD: base64.urlsafe_b64encode(key_salt).decode('ascii'),
        "verification_table": verification_table,
        "game_data": encrypt_dict(save_dict, session_key, compress=True),
        "spectator_game_data": encrypt_dict(
            build_tournament_spectator_save(context, save_dict), c.TOURNAMENT_SPECTATOR_KEY, compress=True),
        # History omitted for tournament saves to reduce file size
        "history": None,
    }
    payload[HOST_MAC_FIELD] = host_mac(payload, master_key, session_key)

    with open(file_path, 'w') as f:
        f.write(history_io.dump_compact_text(payload))

    # Web only: mirror the .gd5tour (and any regen-keys txt above) into
    # IndexedDB so it survives closing the tab. No-op on desktop.
    sync_persisted_dir(c.TOURNAMENT_SAVES_DIR)

    print(f"Tournament file exported to {file_path}")
    return keys_path, all_keys_path

class _InvalidTournament(Exception):
    """The file or the key is not usable. The text tells the player why."""


def _read_tournament_payload(file_path, allow_large):
    try:
        size = os.path.getsize(file_path)
    except OSError:
        raise _InvalidTournament("Could not read tournament file")
    if size > MAX_TOURNAMENT_FILE_BYTES and not allow_large:
        raise migrations.PayloadTooLargeError(
            f"The tournament file is {format_size(size)}, more than {format_size(MAX_TOURNAMENT_FILE_BYTES)}.")
    try:
        with open(file_path, 'r') as f:
            payload = json.load(f)
    except OSError:
        raise _InvalidTournament("Could not read tournament file")
    except (ValueError, RecursionError):
        raise _InvalidTournament("Invalid file format")

    if not isinstance(payload, dict):
        raise _InvalidTournament("Invalid file format")
    return payload


def _find_key_entry(payload, key):
    """Return the verification table, its salt, and the checked entry of this key."""
    ver_table = payload.get("verification_table")
    if not isinstance(ver_table, dict):
        raise _InvalidTournament("Invalid verification data")
    try:
        key_salt = read_key_salt(payload)
    except ValueError:
        raise _InvalidTournament("Invalid verification data")

    entry = ver_table.get(key_index(key, key_salt))
    if not isinstance(entry, dict):
        raise _InvalidTournament("Invalid key")

    role = entry.get("role")
    country_id = entry.get("country_id")
    if role not in ("HOST", "PLAYER", c.TOURNAMENT_SPECTATOR_ROLE):
        raise _InvalidTournament("Invalid tournament role")
    if role == "PLAYER" and country_id is None:
        raise _InvalidTournament("Invalid player entry")
    if role == c.TOURNAMENT_SPECTATOR_ROLE and country_id is not None:
        raise _InvalidTournament("Invalid tournament spectator entry")
    return ver_table, key_salt, entry


def _decrypt_tournament(payload, key, role, entry, key_salt, record_limit):
    """Return the decrypted key record, the session key, and the game data that this role can read."""
    if role == c.TOURNAMENT_SPECTATOR_ROLE:
        # The public key decrypts only the pre-scrubbed spectator projection;
        # it never receives the session key for the host's canonical snapshot.
        decrypted_session = {}
        session_key = None
        game_data = decrypt_dict(payload.get("spectator_game_data"), key, record_limit)
        if not isinstance(game_data, dict):
            raise _InvalidTournament("Tournament does not include spectator data")
    else:
        encrypted_session = entry.get("enc_session")
        if not isinstance(encrypted_session, str):
            raise _InvalidTournament("Invalid key payload")

        decrypted_session = decrypt_dict(encrypted_session, key, record_limit)
        if not isinstance(decrypted_session, dict) or "sk" not in decrypted_session:
            raise _InvalidTournament("Decryption failed (corrupt key payload)")

        session_key = decrypted_session["sk"]
        if not isinstance(session_key, str):
            raise _InvalidTournament("Invalid key payload")

        # Files from older releases have no salt and no MAC.
        if role == "HOST" and key_salt is not None:
            stored_mac = payload.get(HOST_MAC_FIELD)
            if not isinstance(stored_mac, str) or not hmac.compare_digest(
                    stored_mac.encode('utf-8'), host_mac(payload, key, session_key).encode('utf-8')):
                raise _InvalidTournament("The tournament file was changed after the host saved it")

        game_data = decrypt_dict(payload.get("game_data"), session_key, record_limit)
        if not isinstance(game_data, dict):
            raise _InvalidTournament("Failed to decrypt game data")
    return decrypted_session, session_key, game_data


def _restore_private_records(game_data, decrypted_session, role, entry, key, record_limit):
    """Put back the records that the shared snapshot leaves out: all for the host, and a player's own."""
    player_id = entry.get("country_id")
    country_data = game_data.get("nation_data", {})
    if not isinstance(country_data, dict):
        raise _InvalidTournament("Invalid tournament country data")
    if role == "HOST":
        if "mod_data" in decrypted_session:
            game_data["mod_data"] = decrypted_session["mod_data"]
        for field, expected, label in ((LLM_BEHAVIOR_FIELD, str, "LLM behavior"),
                                       (LLM_REPLY_DIAGNOSTICS_FIELD, dict, "LLM reply diagnostics")):
            records = decrypted_session.get(field, {})
            if not isinstance(records, dict) or any(not isinstance(value, expected) for value in records.values()):
                raise _InvalidTournament(f"Invalid tournament {label}")
            for country_id, value in records.items():
                if isinstance(country_data.get(country_id), dict):
                    country_data[country_id][field] = value
    for field, label in (("peace_choices", "peace choices"), ("focus_progress", "focus progress")):
        if role == "HOST":
            records = decrypted_session.get(field, {})
            if not isinstance(records, dict):
                raise _InvalidTournament(f"Invalid tournament {label}")
            for country_id, record in records.items():
                if isinstance(country_data.get(country_id), dict):
                    country_data[country_id][field] = record
        elif role == "PLAYER" and (encrypted_field := f"enc_{field}") in entry:
            record = decrypt_dict(entry[encrypted_field], key, record_limit)
            if not isinstance(record, dict) or not isinstance(country_data.get(player_id), dict):
                raise _InvalidTournament(f"Invalid tournament {label}")
            country_data[player_id][field] = record
    if role == "PLAYER" and "enc_player_supply" in entry:
        summary = decrypt_dict(entry["enc_player_supply"], key, record_limit)
        if not isinstance(summary, dict):
            raise _InvalidTournament("Invalid tournament supply data")
        game_data["player_supply"] = queries.normalize_supply_projection(summary)


def _unpack_tournament(game_data):
    """Write the map folder that the game loads. The caller removes it after the map loads."""
    # Extract raw geometry if present.  Reject a malformed archive here so the
    # player gets a useful load error instead of a later Map-constructor crash.
    raw_map_data = game_data.pop("_raw_map_data", None)
    images = game_data.pop("_images", {})
    if images is None:
        images = {}
    if not isinstance(images, dict) or any(
            name not in TOURNAMENT_IMAGE_NAMES or not isinstance(b64_str, str) for name, b64_str in images.items()):
        raise _InvalidTournament("Invalid tournament image data")

    # Each load gets a new private folder.
    os.makedirs(c.TOURNAMENT_SAVES_DIR, exist_ok=True)
    temp_dir = tempfile.mkdtemp(prefix="temp_load_", dir=c.TOURNAMENT_SAVES_DIR)
    try:
        if raw_map_data:
            with open(os.path.join(temp_dir, "map_data.json"), 'w') as f:
                f.write(history_io.dump_compact_text(raw_map_data))

        for name, b64_str in images.items():
            img_path = os.path.join(temp_dir, name)
            with open(img_path, "wb") as f:
                f.write(base64.b64decode(b64_str, validate=True))

        with open(os.path.join(temp_dir, "meta.json"), 'w') as f:
            f.write(history_io.dump_compact_text(game_data))

    except (OSError, TypeError, ValueError):
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise _InvalidTournament("Invalid tournament data")
    return temp_dir


def load_tournament(file_path, key, *, allow_large=False):
    """
    Loads a tournament file, authenticates with input_key, and applies it to context.
    Returns (Success: bool, Role: str, Country_ID: int/None, ErrorMsg: str)

    A file or record over its size limit raises migrations.PayloadTooLargeError unless
    allow_large is True. The caller asks the player, then loads again with allow_large=True.
    """
    if not os.path.exists(file_path):
        return False, None, None, None, None, "File not found"
    record_limit = None if allow_large else MAX_TOURNAMENT_RECORD_BYTES
    try:
        payload = _read_tournament_payload(file_path, allow_large)
        ver_table, key_salt, entry = _find_key_entry(payload, key)
        role = entry["role"]
        decrypted_session, session_key, game_data = _decrypt_tournament(payload, key, role, entry, key_salt, record_limit)
        keys_dict = decrypted_session.get("keys_dict", {})
        if not isinstance(keys_dict, dict):
            raise _InvalidTournament("Invalid key payload")
        _restore_private_records(game_data, decrypted_session, role, entry, key, record_limit)
        temp_dir = _unpack_tournament(game_data)
    except _InvalidTournament as error:
        return False, None, None, None, None, str(error)

    # The caller caches the table's player indexes for the next export. Indexes
    # in a file from an older release are SHA-256 hashes, so return none of them
    # and the next export indexes every key again.
    reusable_table = ver_table if key_salt is not None else {}
    return True, role, entry.get("country_id"), temp_dir, keys_dict, "Loaded successfully", session_key, reusable_table

def export_move_file(context, file_path, player_key):
    """Export the submitting player's intents for the current tournament turn.

    The session and turn fields make an accidental import of an old move (or a
    move from another tournament using the same player key) detectable by the
    host.  The country field binds the move to the country in the file header.
    These fields live inside the encrypted player payload so they cannot be
    altered without that player's key.  The file has no key hash: a short key
    could be found from it, and decryption already proves the key.
    """
    world_state = world_for(context)
    session_state = session_for(context)
    country_id = session_state.player_country
    if country_id not in world_state.nation_data:
        raise ValueError("Only a tournament country player may export a move file.")

    queries.ensure_unit_ids(world_state.map_data)
    queries.normalize_saved_diplomacy(context)
    commands = collect_map_commands(context, country_id)
    player_data = {"game_version": c.GAME_VERSION, "player_intents": commands, "country_id": country_id}
    if mods := mod_loader.gameplay_mods():
        player_data["mods"] = mods

    session_key = context.session.multiplayer_session_key
    if session_key:
        player_data["tournament_session"] = session_key
    player_data["tournament_turn"] = world_state.time_manager.total_turns

    payload = {
        "country_id": country_id,
        "data": encrypt_dict(player_data, player_key, compress=True)
    }
    
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, 'w') as f:
        f.write(history_io.dump_compact_text(payload))

    # Web only: mirror the .gd5move into IndexedDB so it survives closing the
    # tab. No-op on desktop.
    sync_persisted_dir(c.TOURNAMENT_SAVES_DIR)

def _move_context_error(context, player_data, country_id):
    """Returns a reason a move targets the wrong tournament, turn, or country, if any.

    Old move files did not contain these fields, so they remain loadable for
    an in-progress tournament created by an earlier release.  Every newly
    exported move carries these values and is checked strictly.
    """
    if "country_id" in player_data and player_data["country_id"] != country_id:
        return "was exported for a different country"

    expected_session = context.session.multiplayer_session_key
    move_session = player_data.get("tournament_session")
    if move_session is not None and move_session != expected_session:
        return "belongs to a different tournament"

    if "tournament_turn" in player_data:
        time_manager = context.world.time_manager
        expected_turn = getattr(time_manager, "total_turns", None)
        if player_data["tournament_turn"] != expected_turn:
            return f"is for turn {player_data['tournament_turn']!r}; the host expects turn {expected_turn}"

    return None


def load_move_files(context, move_file_paths, keys_dict, *, accept_older_versions=False, accept_large=False,
                    accept_other_mods=False, loaded_countries=()):
    """
    Loads a list of .gd5move files and applies their orders to the host's map.

    Return counts and per-file rejection details. keys_dict maps country IDs to keys.
    accept_older_versions converts moves from older releases. They are then validated normally.
    A move whose stamp differs from the host's version, or has no stamp, needs this approval.
    accept_large reads a move file or record over its size limit after the host or player confirms it.
    accept_other_mods loads moves that a player made with other gameplay mods than the host's.
    loaded_countries preserves batch duplicate checks during a host's review callbacks.
    """
    world_state = world_for(context)
    processed_move_cids = set(loaded_countries)
    summary = {"loaded": 0, "rejected": 0, "converted": 0, "rejections": [], "loaded_countries": []}

    def reject(file_path, country_id, reason, *, override=None):
        summary["rejected"] += 1
        summary["rejections"].append({"file_path": file_path, "country_id": country_id,
                                      "reason": reason, "overridable": override is not None,
                                      "override": override})

    def _decrypt_move(file_path):
        """Return (file_path, country_id, player_data, error, override)."""
        try:
            size = os.path.getsize(file_path)
            if size > MAX_MOVE_FILE_BYTES and not accept_large:
                return (file_path, None, None,
                        f"The move file is {format_size(size)}, more than {format_size(MAX_MOVE_FILE_BYTES)}.", "size")
            with open(file_path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
        except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as error:
            return file_path, None, None, f"Cannot read the move file: {error}", None

        if not isinstance(payload, dict):
            return file_path, None, None, "Invalid move file: expected a JSON object.", None

        country_id = payload.get("country_id")

        if not isinstance(country_id, str) or country_id not in keys_dict:
            return file_path, None, None, "The country ID has no tournament player key.", None

        player_key = keys_dict[country_id]
        # Only moves from older releases carry this unsalted key hash.
        if "hash" in payload and migrations.legacy_key_index(player_key) != payload["hash"]:
            return file_path, country_id, None, "The player key does not match the host's key.", None

        try:
            player_data = decrypt_dict(payload.get("data"), player_key, None if accept_large else MAX_MOVE_RECORD_BYTES)
        except migrations.PayloadTooLargeError as error:
            return file_path, country_id, None, f"The move record is too large. {error}", "size"
        error = None if isinstance(player_data, dict) else "Cannot decrypt a valid move record with this player's key."
        return file_path, country_id, player_data, error, None
        
    valid_moves = {}

    def _record(result):
        file_path, country_id, player_data, error, override = result
        valid_moves[file_path] = (country_id, player_data, error, override)

    run_with_progress(move_file_paths, _decrypt_move,
                      "Decrypting Move Files...", _record)
                
    for file_path in move_file_paths:
        country_id, player_data, error, override = valid_moves[file_path]
        if error:
            reject(file_path, country_id, error, override=override)
            continue

        try:
            version = migrations.move_version(player_data)
        except ValueError as error:
            reject(file_path, country_id, str(error))
            continue
        if "player_intents" not in player_data:
            reject(file_path, country_id, "Snapshot-format moves are no longer supported. Export the move again with the current game.")
            continue
        if player_data.keys() & {
                "nation_data", "provinces", "research_years", "unit_snapshot", "aircraft_orders",
                "air_transport", "release_subjects", "faction_renames", "appearance_updates", "puppet_siphon_updates"}:
            reject(file_path, country_id, "This move contains retired compatibility data. Export the move again with the current game.")
            continue
        # The stamp only decides whether the host is asked. Conversion runs on every move.
        older_release = version != migrations.CURRENT_VERSION
        if older_release and not accept_older_versions:
            made_with = f"game version v{version}" if version else "an older game version"
            reject(file_path, country_id,
                   f"This move was made with {made_with}. The host runs {c.GAME_VERSION}. "
                   "The host can convert it. The converted move must then pass all normal checks.",
                   override="version")
            continue
        # Only a player with gameplay mods lists them.
        player_mods, host_mods = player_data.get("mods", []), mod_loader.gameplay_mods()
        if player_mods != host_mods and not accept_other_mods:
            reject(file_path, country_id,
                   f"This move was made with {mod_loader.mod_names(player_mods)}. The host uses {mod_loader.mod_names(host_mods)}. "
                   "The host can load it. The move must then pass all normal checks.", override="mods")
            continue
        try:
            migrations.upgrade_move(player_data, queries.get_unit_library(context))
        except ValueError as error:
            reject(file_path, country_id, str(error))
            continue
        context_error = _move_context_error(context, player_data, country_id)
        if context_error:
            reject(file_path, country_id, f"The move {context_error}.")
            continue
        if "factions" in player_data:
            reject(file_path, country_id, "Players cannot replace faction records.")
            continue
        if country_id in processed_move_cids:
            # A country gets one coherent submission per selected batch. Applying two
            # files in picker order previously made the last one silently win.
            reject(file_path, country_id, "This country already has a loaded move in this import.")
            continue
        try:
            service = PlayerActions(context)
            validated = service.validate_draft(country_id, player_data["player_intents"])
        except ValueError as error:
            reject(file_path, country_id, str(error))
            continue
        service.apply_validated_drafts({country_id: validated})
        processed_move_cids.add(country_id)

        # Also mark this country as having submitted a move
        context.session.submitted_moves.add(country_id)
        summary["loaded"] += 1
        summary["converted"] += older_release
        summary["loaded_countries"].append(country_id)
        
    if summary["loaded"] and hasattr(context, 'sync_units_to_data'):
        context.sync_units_to_data()
    if summary["loaded"] and any(
            isinstance(country, dict) and "armies" in country
            for country in world_state.nation_data.values()):
        # Normalize against the final unit set after air transport and volunteer edits.
        queries.normalize_armies(world_state.nation_data, world_state.map_data)

    return summary
