"""P2 exit check: python3 -m harness.run_p2 <product> <mcp_url> <factory_token> [app_token]
Runs discovery on a practice world and writes molds/<product>/mold.yaml."""
import sys
import time

from world import World
from harness.discovery import Discovery
from harness.mold import build_mold


def main(product, url, ftok, atok=""):
    w = World(url, ftok, atok)
    order = f"{product}-{int(time.time())}"
    res = Discovery(w, product, order).run()
    m = build_mold(product, res)
    sha = m.save(f"molds/{product}/mold.yaml")
    print(f"{len(m.rules)} rules, {len(m.defaults())} defaults, sha {sha}")


if __name__ == "__main__":
    main(*sys.argv[1:])
