{
  config,
  lib,
  pkgs,
  ...
}: let
  inherit (import ../../migration/artifacts.nix) racknerd;
  publicIPv4 = racknerd.address;
  directRelay = (builtins.fromJSON (builtins.readFile ((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/cloudflare.json"))).direct_ipv6;
  xrayInbounds = (builtins.fromJSON (builtins.readFile ((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/xray-template.json"))).inbounds;
  realityInbound = lib.findFirst (inbound: inbound.tag == "reality") null xrayInbounds;
in {
  imports = [((import ../../migration/artifacts.nix).hardware "racknerd-vps") ./monitor.nix ((import ../../migration/artifacts.nix).tunnel "racknerd-vps") ../../system/system.nix];
  boot.kernelModules = ["tcp_bbr" "sch_fq"];
  boot.kernel.sysctl = {
    "net.core.default_qdisc" = "fq";
    "net.ipv4.tcp_congestion_control" = "bbr";
  };

  networking = {
    hostName = "racknerd-vps";
    useDHCP = false;
    interfaces.eth0.ipv4.addresses = [
      {
        address = publicIPv4;
        prefixLength = 26;
      }
    ];
    interfaces.eth0.ipv6.addresses = [
      {
        address = directRelay.content;
        prefixLength = 64;
      }
    ];
    defaultGateway = racknerd.gateway;
    defaultGateway6 = {
      address = racknerd.gateway6;
      interface = "eth0";
    };
    nameservers = ["8.8.8.8" "8.8.4.4"];
    # This server has static networking and no dynamic DNS clients.
    resolvconf.enable = false;
    firewall.allowedTCPPorts = [22];
    firewall.extraCommands = ''
      ip6tables -A nixos-fw -i eth0 -d ${directRelay.content} -p tcp --dport ${toString realityInbound.port} -j nixos-fw-accept
    '';
  };
  environment.etc."resolv.conf".text = ''
    nameserver 8.8.8.8
    nameserver 8.8.4.4
  '';
  time.timeZone = "Asia/Shanghai";
  services.openssh = {
    enable = true;
    settings = {
      PermitRootLogin = "prohibit-password";
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
    };
  };
  users.users.root.openssh.authorizedKeys.keys = [
    racknerd.key
  ];
  age.secrets = {
    cf-relay-xray.file = ((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/secrets/xray.age");
    cf-relay-token.file = ((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/secrets/tunnel-token.age");
  };
  systemd.services.cf-relay-xray = {
    description = "Cloudflare relay Xray";
    wantedBy = ["multi-user.target"];
    wants = ["network-online.target"];
    after = ["network-online.target"];
    restartTriggers = [((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/xray-template.json") config.age.secrets.cf-relay-xray.file];
    script = ''
      umask 077
      ${pkgs.jq}/bin/jq --arg realityIPv6 "${directRelay.content}" \
        --slurpfile secret "$CREDENTIALS_DIRECTORY/clients.json" '
          # Keep the same accounting identity across both transports.
          $secret[0].clients as $clients
          | if (($clients | length) > 0
                and all($clients[]; (.email | test("^client-[1-9][0-9]*$")))
                and (($clients | unique_by(.email) | length) == ($clients | length))
                and (($clients | unique_by(.id) | length) == ($clients | length)))
            then . else error("Invalid or duplicate client identity") end
          | (.inbounds[] | select(.tag == "websocket")).settings.clients = $clients
          | (.inbounds[] | select(.tag == "reality")) |= (
              .listen = $realityIPv6
              | .settings.clients = ($clients | map(. + {flow: "xtls-rprx-vision"}))
              | .streamSettings.realitySettings.privateKey = $secret[0].reality.privateKey
              | .streamSettings.realitySettings.shortIds = $secret[0].reality.shortIds
            )
        ' \
        ${((import ../../migration/artifacts.nix).file "hosts/racknerd-vps/xray-template.json")} > "$RUNTIME_DIRECTORY/config.json"
      ${pkgs.xray}/bin/xray run -test -config "$RUNTIME_DIRECTORY/config.json"
      exec ${pkgs.xray}/bin/xray run -config "$RUNTIME_DIRECTORY/config.json"
    '';
    serviceConfig = {
      DynamicUser = true;
      LoadCredential = "clients.json:${config.age.secrets.cf-relay-xray.path}";
      RuntimeDirectory = "cf-relay-xray";
      RuntimeDirectoryMode = "0700";
      AmbientCapabilities = ["CAP_NET_BIND_SERVICE"];
      CapabilityBoundingSet = ["CAP_NET_BIND_SERVICE"];
      Restart = "on-failure";
      RestartSec = 5;
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
    };
  };
  systemd.services.cf-relay-tunnel = import ../../system/cloudflare-tunnel.nix {
    inherit lib pkgs;
    credential = config.age.secrets.cf-relay-token;
    description = "Cloudflare relay tunnel";
  };
  environment.systemPackages = with pkgs; [curl jq vim];
  nix.settings.max-jobs = 1;
  system.stateVersion = "26.05";
}
