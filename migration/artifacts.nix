# Pinned public material only. Never follow the production branch at evaluation time.
let
  source = (builtins.fetchTree {
    type = "github";
    owner = "fymen";
    repo = "play-with-nixOS";
    rev = "63880d9c1d3d1feaca1e78394267d253bb081654";
    narHash = "sha256-k9ZxGDiw9yfz9lUyD4NdbUf27WoJQBsqTvUNxsunxRo=";
  }).outPath;
  file = name: builtins.path { path = source + "/" + name; };
  # Read data only from the exact source above. Field positions belong to
  # this revision. Review every extraction if the snapshot is ever replaced.
  fields = name: let
    lines = builtins.filter builtins.isString (builtins.split "\n" (builtins.readFile (source + "/" + name)));
    line = n: builtins.elemAt lines (n - 1);
    capture = n: pattern: let
      match = builtins.match pattern (line n);
    in assert match != null && builtins.length match == 1; builtins.head match;
  in {
    inherit capture;
    string = n: capture n ''[^"]*"([^"]+)"[^"]*'';
  };
  machine = host: fields "hosts/${host}/configuration.nix";
  edge = machine "104-vps";
  relay = machine "racknerd-vps";
  oracle = machine "oracle-vps";
  base = machine "vps";
  key = n: base.capture n ".*[']{2}(ssh-[^']+)[']{2}.*";
in {
  inherit file;
  edge = {
    keys = map edge.string [ 73 74 ];
    operator = edge.string 82;
    guest = edge.string 88;
  };
  oracle = {
    key = oracle.string 120;
    target = oracle.string 25;
    serverName = oracle.string 27;
  };
  racknerd = {
    key = relay.string 61;
    address = relay.string 7;
    gateway = relay.string 34;
    gateway6 = relay.string 36;
  };
  site = {
    rootKey = key 105;
    ownerKey = key 106;
    contact = base.string 110;
    domain = base.string 115;
    root = base.string 118;
  };
  # The relay tool reads only the WebSocket address, never upstream code.
  websocket = (fields "scripts/relay_users.py").capture 161 ''.*"([0-9.]+:443)".*'';
  git = source + "/config/git.nix";
  hardware = host: source + "/hosts/" + host + "/hardware-configuration.nix";
  links = args: (import (source + "/hosts/104-vps/configuration.nix") args).systemd.network;
  tunnel = host: source + "/hosts/" + host + "/tsubasa.nix";
}
