# This file is part of Element42's modified version of pretix: its tooling (element42/).
"""
A writable root for django-compressor. Its default root, the built package's static
files, is in the read-only Nix store, where compressor cannot write its output (the
widget's CSS). The tests (test.sh) and the preview (preview.sh) use this one instead.
"""
import os


def writable_static_root(static_root, root):
    """
    Makes ``root`` a directory tree that links to every file under ``static_root`` and
    returns it. Compressor's finder serves those files from there too (the widget's
    built JS). A link from an earlier build is renewed; compressor's own output stays.
    """
    for directory, _, files in os.walk(static_root):
        copy = os.path.join(root, os.path.relpath(directory, static_root))
        os.makedirs(copy, exist_ok=True)
        for name in files:
            link = os.path.join(copy, name)
            if os.path.islink(link):
                os.remove(link)
            if not os.path.exists(link):
                os.symlink(os.path.join(directory, name), link)
    return root
