# Using C++ for Game Logic

This note is for anyone who wants to make turns faster by moving Python code to C++.
It is advice, not current behavior. The game has no C++ code of its own.

**Do not rewrite the turn logic in C++ now.** No single function uses most of the turn, so a few C++ functions give a small gain. A large gain needs most of the AI in C++. Look for repeated work in the Python code first. Use C++ for one large, self-contained calculation, after a profile shows that it is slow.

## Why a rewrite is a poor choice now

### The time is spread out

Most of a turn is AI work. The turn rules that people usually want to move, combat and movement, are a small part.

| Part of an average turn | 1939 world | 1914 world (detailed) |
| --- | --- | --- |
| AI and diplomacy preparation | 71% | 70% |
| All turn resolution | 19% | 21% |
| Combat and movement only | 2.5% | 3.7% |

If combat and movement took no time at all, a turn would be less than 4% faster.

The most expensive single operation is `dict.get`, at about 15% of the time. Calls to it come from all parts of the code, so there is no one place to fix.

### Python fixes cost less

These changes gave the same game results as before and needed no new build work:

| Change | Turn time saved |
| --- | --- |
| Build the defender list for air missions once | About 10% on 1914 world (detailed) |
| Remove repeated work from AI air orders | 3% to 7% without AI workers, 0% to 3% with them |

A faster algorithm in Python also helps every platform at once.

### The game rules must have one owner

The UI, AI, multiplayer, and turn processing share the same Python rules. If C++ has its own copy of a rule, the two copies can become different. For example, a preview could then show a result that the turn does not produce.

A large rewrite must move the rules too. `map_logic/ai`, `map_logic/system32`, and `data/queries` have about 32,000 lines.

## Best areas for C++

The shares below come from three late AI turns without AI workers. They are the most that C++ could remove, not the expected gain.

| Area | Share of the turn | Share that is not game rules | Suitability |
| --- | --- | --- | --- |
| Visibility: `get_visible_provinces` in `data/queries/countries.py` | 3.5% to 4% | Most of it | **Best first test.** It is simple and self-contained. Python must still collect the owners and unit locations. |
| Supply areas: `_area_map` in `data/queries/supply.py` | 2% to 3% | Most of it | **Good.** It finds the connected parts of the map. |
| Path search: `search_target_paths` in `map_logic/ai/ai_movement_paths.py` | 4% to 6% | About 1% | **Only with entry tables.** See below. |
| Transit routes: `_transit_routes` in `map_logic/ai/ai_world.py` | About 5% | Less than 0.5% | **Only with entry tables.** See below. |
| Battle forecasts: `projected_incoming_damage` in `map_logic/system32/combat_rules.py` | 2% to 7% | Almost none | **Hard.** It needs the combat rules in C++. Each call is short, at about 0.25 ms. |

**All five areas together are only 18% to 22% of a turn.** Without the game rules, they are about 7% to 8%.

**Entry tables:** the path searches spend most of their time on the question "can this unit enter this tile?" The answer uses diplomacy, ownership, and unit rules. C++ helps only if Python first puts all the answers for one country in an array. Try that change in Python before you write any C++, because the table could give most of the gain by itself.

### Poor areas for C++

- **AI decisions and diplomacy:** they use many rules and change often.
- **Supply as a whole:** `_build_network` is 8% to 9% of a turn, but most of that is province output and other economy rules.
- **Turn phases that change units and provinces:** C++ would have to write many results back into the Python dictionaries.
- **Calculations that NumPy can do:** NumPy is already compiled code, and the game already includes it.

## When C++ could be useful

Use C++ when all of these are true:

1. A profile of a real, slow game shows that one calculation uses a large part of the turn. As a guide, look for 20% or more.
2. The Python algorithm has no repeated work left to remove.
3. NumPy cannot do the calculation well.
4. The input and output are numbers, such as tile indexes, owners, and distances.
5. One call does a lot of work, such as a search of the full map.
6. The calculation does not need game rules, or all callers can use the C++ version.

Examples that could meet these conditions:

- Maps with many more provinces than the current ones.
- A new AI that looks several turns ahead and tests thousands of positions.
- A new map calculation that runs for every country, every turn.

**A native AI planner** is the other option. Python sends the world state once, and C++ returns all the orders. This could make turns 2 to 4 times faster. That number is an estimate, not a test result. It needs most of the AI and its rules in C++, so treat it as a separate project.

## When C++ is slower

C++ cannot use the Python dictionaries quickly. Python must convert the data to arrays and then convert the result back. For a small call, this costs more than the calculation.

A test version of `tiles_in_reach` on the 1939 world map gave these times for one search:

| Average tiles found | Python | C++ | Result |
| --- | --- | --- | --- |
| 1,460 | 355 us | 90 us | 3.9 times faster |
| 139 | 30 us | 18 us | 1.7 times faster |
| 19 | 4 us | 10 us | 2.5 times slower |

The C++ times do not include the setup. The neighbor arrays took 1.5 ms once per map. The list of open tiles took 0.09 ms, and it must be made again when the rules change for a country. That is as long as one full C++ search.

C++ is usually a bad choice when:

- the function is short and runs many thousands of times
- the input changes before each call, so the arrays must be built again
- C++ must call back into Python for a rule
- the result is a large set or dictionary that Python must build again

## How it would work

Put the C++ code in a shared library and load it with `ctypes`, which is part of Python. The game already does this for SoLoud (audio) and dragoman (save translation).

Keep the library behind the existing Python function. The callers then do not change:

    AI or UI code -> existing Python function -> ctypes -> shared library

The C++ side uses plain C names and number arrays. See [Example code](#example-code) for a complete version.

Prefer `ctypes` to `pybind11` or Cython. Those normally need a different file for each Python version, and the desktop and web builds use different versions. One `ctypes` library for each platform works with all of them.

## Possible problems

### Builds

A Windows DLL works only on Windows. Every platform needs its own file, built from the same C++ code:

| Platform | File | Main difficulty |
| --- | --- | --- |
| Windows and Windows 7 | `.dll` | It must not need system functions or runtime files that Windows 7 does not have. |
| Linux | `.so` | A library built on a new system can fail on an older one. |
| macOS | `.dylib` | It needs both Intel and Apple chips. The current SoLoud file is Intel only. |
| Web and Android | WebAssembly `.so` | The compiler must be compatible with the Pygbag runtime. Android uses the web build. |

Only the Windows version of the test library was built and run.

Each library also needs these changes:

- Add the desktop files to `NATIVE_BINARIES` in `data/io/game_files.py`.
- Add the web file to `WEB_SOURCE_FILES` in `compilation_scripts/build_manifest.py`.
- Add the macOS file to `compilation_scripts/setup.py` and `compilation_scripts/build_support.py`.
- Add a GitHub workflow that builds the libraries. Make each game build fail if its library is missing.

People who change the C++ code need a compiler. People who only run the game from source need a ready-made library in the repository.

### Different results

- **Missing library:** a Python fallback makes a second copy of the rule. Ship the library on every platform instead.
- **Old library:** C++ code and its built files can become different. Give the library a version number and check it when the game starts.
- **Decimal numbers:** compilers can round differently. A very small difference can change an AI decision, so the same save could continue differently on two platforms. Prefer whole numbers.
- **Order of results:** the AI can depend on which tile comes first. C++ must return tiles in the same order as Python.

### Mods

- A code mod can change prepared Python functions through `modding.py`. C++ code does not call those changed functions, so the mod would have no effect there.
- The mod sandbox blocks the loading of a library while mod code runs. Load the library when the game starts, not when a function first needs it. See [Mod Sandbox Security Model](other/SANDBOX_SECURITY.md).

### Crashes and maintenance

- A Python error gives a message and a traceback. A C++ memory error can close the game with no message, and the player can lose unsaved progress.
- Check all array sizes in Python before each call.
- Contributors must know both languages, and debugging across them is harder.

## Example code

This is the test version of `tiles_in_reach` that gave the times in [When C++ is slower](#when-c-is-slower). It was built and run on Windows only. It is an example, not finished game code.

### C++: `gd5_native.cpp`

The map is two arrays. `links` holds the neighbors of all tiles, one tile after the other. `first` tells where each tile's neighbors start.

```cpp
#include <cstdint>
#include <vector>

#if defined(_WIN32)
#define GD5_API extern "C" __declspec(dllexport)
#else
#define GD5_API extern "C" __attribute__((visibility("default")))
#endif

GD5_API int32_t gd5_abi_version() { return 1; }

// Tile i has the neighbors links[first[i]] to links[first[i + 1] - 1].
// Writes the reached tiles and their steps, nearest first. Returns how many.
GD5_API int32_t gd5_tiles_in_reach(int32_t tile_count, const int32_t* first, const int32_t* links,
                                   const uint8_t* can_enter, int32_t start, int32_t limit,
                                   int32_t* out_tiles, int32_t* out_steps) {
    std::vector<uint8_t> seen(tile_count, 0);
    int32_t count = 0;
    seen[start] = 1;
    out_tiles[count] = start;
    out_steps[count++] = 0;
    for (int32_t at = 0; at < count; ++at) {
        if (limit >= 0 && out_steps[at] >= limit) break;
        for (int32_t link = first[out_tiles[at]]; link < first[out_tiles[at] + 1]; ++link) {
            const int32_t tile = links[link];
            if (seen[tile] || !can_enter[tile]) continue;
            seen[tile] = 1;
            out_tiles[count] = tile;
            out_steps[count++] = out_steps[at] + 1;
        }
    }
    return count;
}
```

### Python: `native.py`

`TileGraph` changes the map into arrays once. `mask` makes the list of open tiles. `tiles_in_reach` calls C++ and changes the result back into a dictionary.

```python
import ctypes, os
import numpy as np
_library = ctypes.CDLL(os.path.join(os.path.dirname(os.path.abspath(__file__)), "win64-gd5native.dll"))
assert _library.gd5_abi_version() == 1
_ints = np.ctypeslib.ndpointer(np.int32, flags="C_CONTIGUOUS")
_bytes = np.ctypeslib.ndpointer(np.uint8, flags="C_CONTIGUOUS")
_search = _library.gd5_tiles_in_reach
_search.argtypes = (ctypes.c_int32, _ints, _ints, _bytes, ctypes.c_int32, ctypes.c_int32, _ints, _ints)
_search.restype = ctypes.c_int32

class TileGraph:
    """The map's neighbor lists as flat arrays. Build it once for each map."""
    def __init__(self, neighbor_ids):
        self.ids = list(neighbor_ids)
        self.places = {tile: place for place, tile in enumerate(self.ids)}
        links = [[self.places[near] for near in neighbor_ids[tile] if near in self.places] for tile in self.ids]
        self.first = np.cumsum([0, *map(len, links)], dtype=np.int32)
        self.links = np.array([near for row in links for near in row], dtype=np.int32)
        self.tiles, self.steps = (np.empty(len(self.ids), dtype=np.int32) for _ in range(2))
    def mask(self, allowed):
        return np.array([tile in allowed for tile in self.ids], dtype=np.uint8)
    def tiles_in_reach(self, start, mask, limit=None):
        count = _search(len(self.ids), self.first, self.links, mask, self.places[start],
                        -1 if limit is None else limit, self.tiles, self.steps)
        ids = self.ids
        return {ids[place]: steps for place, steps in zip(self.tiles[:count].tolist(), self.steps[:count].tolist())}
```

### Build on Windows

Run this in the Visual Studio "x64 Native Tools" command prompt. `/MT` puts the C++ runtime inside the DLL, so players do not have to install it.

```bat
cl /nologo /O2 /EHsc /MT /LD /std:c++17 gd5_native.cpp /Fe:win64-gd5native.dll
```

### Use

```python
graph = TileGraph({1: [2], 2: [1, 3], 3: [2]})  # {tile ID: neighbor IDs}
mask = graph.mask({1, 2, 3})                    # tiles that the unit can enter
graph.tiles_in_reach(1, mask)                   # {1: 0, 2: 1, 3: 2}, tile ID to steps
```

### Limits of this example

- It starts from one tile. The Python function accepts several.
- It returns a full dictionary. The Python function gives one tile at a time, so its callers can stop early.
- The output arrays are reused for each call, so two threads cannot use the same `TileGraph` at once.
- C++ does not check the inputs. A wrong array size can close the game.
- It loads only the Windows file and has no error message for a missing library.

## Steps before any C++ work

1. Profile a slow game and find the exact function.
2. Look for repeated work and fix it in Python.
3. Try NumPy or a lookup table.
4. Measure the calculation and the data conversion separately.
5. Build a test version for Windows only, in a copy of the project. Stop if the complete turn is not clearly faster.
6. Build the web version next, because it is the hardest one. Stop if it does not work.
7. Compare the game results with `scripts/checks/turn_digest.py`, with and without `--order-workers`.
8. Add the other platforms and the build checks.

Good first tests are visibility and supply areas.

## About the measurements

The times come from a Ryzen 7 9800X3D on Windows, with LLM replies off, in January 2027. The first table uses turns 3 to 18 with AI workers on. The table of C++ areas uses the last 3 of 18 turns with AI workers off, and some small Python calls look slower than they are because of the profiler.

Slower PCs, long games, and games with human players can give different results. Measure again before you make a decision.
