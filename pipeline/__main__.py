"""pipeline bootstrap:
  python -m pipeline ingest | topology | joins | index [--force] | plan
  python -m pipeline run --workers N [--shard H2/FR/pipe] [--run-id R] [--limit N]
      stop anytime (Ctrl-C or `stop`); the same command resumes the active run
      for that shard (pointer: work/runs/active.json); --fresh forces a new run
  python -m pipeline collect [run_id] | patch [run_id] | report [run_id]
  python -m pipeline prove [run_id] | explain <file> <element_id> <attr>
  python -m pipeline override <run_id> <job_id> --note TEXT [--verdict V]
      [--pe yes|no] [--ops JSON|--ops-file F] [--repatch]
  python -m pipeline matrix | atlas
  python -m pipeline map [--version N] [--only H2|CH4]
  python -m pipeline attribution [--version N]
      per-country attribution mix of the H2 base network -> reports/
  python -m pipeline edit [--port 8777] [--version N] [--topo H2|CH4]
      visual editor in the browser: move nodes, draw/delete pipes,
      reconnect ends, edit attributes -> saves the same XML shape back
  python -m pipeline facilities [--version N] [--radius 25] [--dry] [--in-place]
      add h2inframap facilities (storage, production, demand, distribution,
      terminals) to the topology as SIMONE storage / metering station elements
  python -m pipeline h2imnet [--version N] [--dry]
      insert the parts of h2inframap.eu corridors that no pipe of ours covers
  python -m pipeline stop | retrieve-test --shard CH4/DK/dn [--n 3]
  python -m pipeline osm-topo [lines|match|segment|fit|write|verify|report|viz|all]
  python -m pipeline extract [--tier 3] [--limit N] [--workers 4] [--seed] [--force]
  python -m pipeline projlist
"""
import sys


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    cmd = sys.argv[1]
    rest = sys.argv[2:]
    if cmd == "ingest":
        from . import ingest
        ingest.run()
    elif cmd == "topology":
        from . import topo
        topo.run()
    elif cmd == "joins":
        from . import joins
        only = rest[rest.index("--only") + 1] if "--only" in rest else None
        joins.run(only)
    elif cmd == "index":
        from . import retrieve
        retrieve.build(force="--force" in rest)
    elif cmd == "plan":
        from . import plan
        plan.run()
    elif cmd == "run":
        from . import run as runner
        import argparse
        ap = argparse.ArgumentParser()
        ap.add_argument("--workers", type=int, default=4)
        ap.add_argument("--shard", default=None)
        ap.add_argument("--run-id", default=None)
        ap.add_argument("--limit", type=int, default=0)
        ap.add_argument("--fresh", action="store_true",
                        help="start a new run instead of resuming the active one")
        a = ap.parse_args(rest)
        runner.run(a.workers, a.shard, a.run_id, a.limit, a.fresh)
    elif cmd == "collect":
        from . import collect
        collect.collect(rest[0] if rest else None)
    elif cmd == "patch":
        from . import patch
        patch.patch(rest[0] if rest else None)
    elif cmd == "report":
        from . import report
        report.report(rest[0] if rest else None)
    elif cmd == "report-ch4":
        from . import report4
        report4.report4(rest[0] if rest else None)
    elif cmd == "prove":
        from . import prove
        sys.exit(prove.prove(rest[0] if rest else None))
    elif cmd == "matrix":
        from . import matrix
        matrix.run()
    elif cmd == "ecmap":
        from . import ecmap
        ecmap.run()
    elif cmd == "refs":
        from . import refs
        refs.build()
    elif cmd == "edit":
        from . import editor
        import argparse
        ap = argparse.ArgumentParser()
        ap.add_argument("--port", type=int, default=8777)
        ap.add_argument("--version", type=int)
        ap.add_argument("--topo", choices=["CH4", "H2"], default="H2")
        a = ap.parse_args(rest)
        editor.serve(a.port, a.version, a.topo)
    elif cmd == "facilities":
        from . import facilities
        facilities.main(rest)
    elif cmd == "h2imnet":
        from . import h2imnet
        h2imnet.main(rest)
    elif cmd == "map":
        from . import viz
        import argparse
        ap = argparse.ArgumentParser()
        ap.add_argument("--version", type=int)
        ap.add_argument("--only", choices=["CH4", "H2"])
        a = ap.parse_args(rest)
        viz.map_version(a.version, a.only)
    elif cmd == "attribution":
        from . import viz
        import argparse
        ap = argparse.ArgumentParser()
        ap.add_argument("--version", type=int)
        a = ap.parse_args(rest)
        viz.attribution_report(a.version)
    elif cmd == "atlas":
        from . import atlas
        if rest and rest[0] == "--check":
            sys.exit(atlas.check())
        atlas.build()
    elif cmd == "validate":
        from . import validate
        validate.run()
    elif cmd == "replay":
        from . import replay
        replay.run(rest[0])
    elif cmd == "override":
        from . import override
        override.main(rest)
    elif cmd == "explain":
        from . import prove
        prove.explain(*rest)
    elif cmd == "stop":
        from . import config as C
        from .util import now_iso
        C.STOP_FILE.write_text(now_iso())
        print(f"stop requested -> {C.STOP_FILE}")
    elif cmd == "osm-topo":
        from . import osmtopo
        osmtopo.run(rest[0] if rest else "all")
    elif cmd == "extract":
        from . import extract
        import argparse
        ap = argparse.ArgumentParser()
        ap.add_argument("--tier", type=int, default=3)
        ap.add_argument("--limit", type=int, default=0)
        ap.add_argument("--workers", type=int, default=4)
        ap.add_argument("--seed", action="store_true")
        ap.add_argument("--force", action="store_true")
        ap.add_argument("--match", default=None)
        ap.add_argument("--model", default=None)
        a = ap.parse_args(rest)
        extract.run(a)
    elif cmd == "dedup":
        from . import extract
        extract.ensure_schema()
        extract.dedup_projects()
    elif cmd == "projlist":
        from . import extract
        extract.ensure_schema()
        extract.projlist()
    elif cmd == "match":
        import argparse
        from . import match
        ap = argparse.ArgumentParser()
        ap.add_argument("--force", action="store_true")
        a = ap.parse_args(rest)
        match.build(force=a.force)
    elif cmd == "retrieve-test":
        import argparse
        from . import retrieve
        ap = argparse.ArgumentParser()
        ap.add_argument("--shard", required=True)
        ap.add_argument("--n", type=int, default=3)
        a = ap.parse_args(rest)
        retrieve.test(a.shard, a.n)
    else:
        print(f"unknown command: {cmd}")
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
