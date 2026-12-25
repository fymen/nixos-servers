{ lib, ... }:
let
  inbounds = (builtins.fromJSON (builtins.readFile ((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/xray-template.json"))).inbounds;
  reality = lib.findFirst (i: i.tag == "reality") null inbounds;
in {
  imports = [
    (import ../../system/relay-monitor {
      name = "racknerd-monitor";
      title = "RackNerd";
      aliases = ((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/secrets/aliases.age");
      port = 9091;
      realityPort = reality.port;
      websocket = true;
    })
  ];
}
