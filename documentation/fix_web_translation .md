## Fix a web translation version mismatch

If **Translate (web)** or the web build reports `libdragoman.so is not open-dragoman <version>`, the WebAssembly file in the repository differs from the release file for the version in `requirements.txt`. Dependabot can update the Python package version while the browser still uses the old WebAssembly file.

From the repository root on the branch that contains the intended version, remove the old `libdragoman.so` and run the [download script](../scripts/dependencies/fetch_dragoman_wasm.py). The script reads the version from `requirements.txt` and skips the download if `libdragoman.so` already exists.

Run these commands in Windows PowerShell.

```powershell
Remove-Item -LiteralPath .\libdragoman.so -ErrorAction Stop
python .\scripts\dependencies\fetch_dragoman_wasm.py
```

Run this command on macOS or Linux.

```bash
rm libdragoman.so && python scripts/dependencies/fetch_dragoman_wasm.py
```

Check that the script reports `wrote libdragoman.so`. Include the replacement file with the version change in the same pull request, or open a follow-up pull request if the version change already merged. On the pull request with the replacement file, check that **Translate (web)** passes both **The committed WebAssembly module matches the pin** and **Convert a map inside WebAssembly**.