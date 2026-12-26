{ config, inputs, lib, pkgs, ... }:
let
  inherit (import ../../migration/artifacts.nix) edge;
  xray = lib.getExe pkgs.xray;
  xrayConfig = "\${CREDENTIALS_DIRECTORY}/config.json";
in {
  imports = [
    ((import ../../migration/artifacts.nix).hardware "104-vps")
    ./disk-config.nix
    inputs.disko.nixosModules.disko
    ../../system/system.nix
    (import ../../system/relay-monitor {
      name = "relay-monitor";
      title = "104 VPS";
      aliases = ((import ../../migration/artifacts.nix).file "hosts/104-vps/secrets/aliases.age");
      port = 9092;
      realityPort = 443;
      websocket = false;
    })
  ];

  networking = {
    hostName = "104-vps";
    useDHCP = false;
    useNetworkd = true;
    firewall.allowedTCPPorts = [22 443];
  };
  systemd.network = (import ../../migration/artifacts.nix).links { inherit config inputs lib pkgs; };

  time.timeZone = "Asia/Shanghai";
  services = {
    qemuGuest.enable = true;
    resolved.enable = true;
    # Restore this machine's existing state before starting the daemon.
    tailscale = {
      enable = true;
      openFirewall = true;
    };
    openssh = {
      enable = true;
      settings = {
        PasswordAuthentication = false;
        KbdInteractiveAuthentication = false;
        PermitRootLogin = "prohibit-password";
      };
    };
  };

  users.users.root.openssh.authorizedKeys.keys = edge.keys;

  users.groups.${edge.operator}.gid = 1002;
  users.groups.${edge.guest}.gid = 1003;
  users.users.${edge.operator} = {
    isNormalUser = true;
    uid = 1002;
    group = edge.operator;
    openssh.authorizedKeys.keys = [ (builtins.head config.users.users.root.openssh.authorizedKeys.keys) ];
  };
  users.users.${edge.guest} = {
    isNormalUser = true;
    uid = 1003;
    group = edge.guest;
    hashedPasswordFile = config.age.secrets.${edge.guest}.path;
  };

  age.secrets.${edge.guest}.file = (import ../../migration/artifacts.nix).file "hosts/104-vps/secrets/${edge.guest}.age";
  age.secrets.relay-xray.file = ((import ../../migration/artifacts.nix).file "hosts/104-vps/secrets/xray.age");
  systemd.services.xray = {
    description = "104 VLESS REALITY relay";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];
    restartTriggers = [ ((import ../../migration/artifacts.nix).file "hosts/104-vps/secrets/xray.age") ];
    serviceConfig = {
      DynamicUser = true;
      LoadCredential = "config.json:${config.age.secrets.relay-xray.path}";
      ExecStartPre = "${xray} run -test -format json -config ${xrayConfig}";
      ExecStart = "${xray} run -format json -config ${xrayConfig}";
      AmbientCapabilities = [ "CAP_NET_BIND_SERVICE" ];
      CapabilityBoundingSet = [ "CAP_NET_BIND_SERVICE" ];
      NoNewPrivileges = true;
      ProtectHome = true;
      ProtectSystem = "strict";
      PrivateTmp = true;
      Restart = "on-failure";
      RestartSec = 5;
    };
  };

  environment.systemPackages = [ pkgs.curl ];
  system.stateVersion = "26.11";
}
