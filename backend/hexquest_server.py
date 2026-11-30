"""Entry script for the bundled server (PyInstaller cannot freeze `python -m hexquest`). See hexquest/__main__.py."""
import multiprocessing

from hexquest.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
