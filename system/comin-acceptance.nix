# Only imported for inventory hosts managed by Comin.
{ config, lib, pkgs, host, ... }:
let
  source = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../inventory/hosts.json
      ../scripts/inventory.py
      ../scripts/doctor.py
      ../scripts/comin_accept.py
    ];
  };
in {
  # The hook runs before Comin updates its in-memory deployment status.
  # Queue an independent check instead of waiting on the daemon inside it.
  services.comin.postDeploymentCommand = pkgs.writeShellScript "schedule-comin-acceptance" ''
    exec ${pkgs.systemd}/bin/systemctl --no-block restart comin-acceptance.timer
  '';

  # The timer also covers the initial deployment, daemon restarts and
  # commits that reuse an already active system and skip the hook.
  systemd.timers.comin-acceptance = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnActiveSec = "30s";
      OnUnitInactiveSec = "15min";
      AccuracySec = "5s";
    };
  };

  systemd.services.comin-acceptance = {
    description = "Verify the local Comin deployment and service health";
    after = [ "comin.service" ];
    path = [ config.services.comin.package pkgs.systemd pkgs.iproute2 ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${lib.getExe pkgs.python3} -I -B ${source}/scripts/comin_accept.py ${host}";
      TimeoutStartSec = "180s";
      NoNewPrivileges = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      PrivateDevices = true;
      CapabilityBoundingSet = "";
      RestrictAddressFamilies = [ "AF_UNIX" "AF_NETLINK" "AF_INET" "AF_INET6" ];
      IPAddressDeny = "any";
      IPAddressAllow = "localhost";
    };
  };
}
