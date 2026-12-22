"""The bb commands built so far take no URL, host or path, so the seat hook's checks hold."""

from bb import cli


def test_every_subcommand_has_no_path_like_option():
    p = cli.parser()
    sub = next(a for a in p._actions if a.dest == "cmd")
    for name, sp in sub.choices.items():
        for act in sp._actions:
            for opt in act.option_strings:
                assert not any(w in opt for w in ("url", "host", "path-out", "file", "dir")), (name, opt)
