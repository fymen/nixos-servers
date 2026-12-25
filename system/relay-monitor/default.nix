{ name, title, aliases, port, realityPort, websocket }:
{ config, pkgs, ... }:
let
  app = pkgs.runCommand name {} ''
    mkdir -p "$out"
    cp ${./monitor.py} "$out/monitor.py"
    substitute ${./monitor.html} "$out/index.html" \
      --replace-fail '@relayName@' '${title}' \
      --replace-fail '@protocols@' '${if websocket then "WebSocket &amp; REALITY" else "REALITY"}'
  '';
in {
  age.secrets."${name}-aliases".file = aliases;
  systemd.services.${name} = {
    restartTriggers = [ aliases ];
    description = "${title} read-only relay dashboard";
    wantedBy = [ "multi-user.target" ];
    after = [ (if websocket then "cf-relay-xray.service" else "xray.service") ];
    path = [ pkgs.xray pkgs.systemd pkgs.iproute2 ];
    # Set only when the plan's monthly allowance is known. Xray measures
    # application traffic, not the provider's billable interface counters.
    environment.REALITY_PORT = toString realityPort;
    environment.MONITOR_PORT = toString port;
    environment.WEBSOCKET = if websocket then "1" else "0";
    environment.MONTHLY_GIB = "0";
    serviceConfig = {
      ExecStart = "${pkgs.python3}/bin/python3 -I -B ${app}/monitor.py";
      LoadCredential = "aliases.json:${config.age.secrets."${name}-aliases".path}";
      DynamicUser = true;
      StateDirectory = name;
      StateDirectoryMode = "0700";
      WorkingDirectory = "/var/lib/${name}";
      UMask = "0077";
      Restart = "on-failure";
      RestartSec = 5;
      Nice = 10;
      CPUQuota = "12%";
      MemoryMax = "112M";
      TasksMax = 32;
      NoNewPrivileges = true;
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectControlGroups = true;
      CapabilityBoundingSet = "";
      RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" "AF_NETLINK" ];
      IPAddressDeny = "any";
      IPAddressAllow = "localhost";
    };
  };
}
