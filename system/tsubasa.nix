{name, interface, address, tunnel, secret}:
{config, lib, pkgs, ...}: let
  inherit (import ../packages/tsubasa.nix {inherit pkgs;}) server;
  password = config.age.secrets.tsubasa;
in {
  nixpkgs.config.allowUnfreePredicate = pkg: lib.getName pkg == "tsubasa";
  age.secrets.tsubasa.file = secret;
  networking.firewall.extraCommands = ''
    iptables -A nixos-fw -i ${interface} -d ${address} -p udp --dport 15300:15303 -j nixos-fw-accept
  '';

  systemd.services.tsubasa = {
    description = "${name} Tsubasa streams exit";
    wantedBy = ["multi-user.target"];
    wants = ["network-online.target"];
    after = ["network-online.target" "firewall.service"];
    restartTriggers = [password.file];
    path = [pkgs.iproute2];
    # A streams-only peer cannot inject IP packets. No gateway, NAT or ip_forward.
    script = ''
      set -eu
      key=$(cat "$CREDENTIALS_DIRECTORY/password")
      [[ "$key" =~ ^[0-9a-f]{64}$ ]] || exit 1
      printf '[desktop]\npassword = "%s"\nips = "none"\n' "$key" > peers.toml
      exec ${lib.getExe server} -mode server -listen ${address}:15300-15303 \
        -tun tsub0 -tun-addr ${tunnel} -peers "$RUNTIME_DIRECTORY/peers.toml" \
        -streams -fec -obfs
    '';
    serviceConfig = {
      LoadCredential = "password:${password.path}";
      DynamicUser = true;
      RuntimeDirectory = "tsubasa";
      RuntimeDirectoryMode = "0700";
      WorkingDirectory = "/run/tsubasa";
      UMask = "0077";
      AmbientCapabilities = ["CAP_NET_ADMIN"];
      CapabilityBoundingSet = ["CAP_NET_ADMIN"];
      DeviceAllow = ["/dev/net/tun rw"];
      NoNewPrivileges = true;
      ProtectHome = true;
      ProtectSystem = "strict";
      ProtectKernelTunables = true;
      PrivateTmp = true;
      Nice = 10;
      CPUQuota = "65%";
      MemoryHigh = "224M";
      MemoryMax = "320M";
      Restart = "on-failure";
      RestartSec = 8;
    };
    environment.GOMEMLIMIT = "176MiB";
  };
}
