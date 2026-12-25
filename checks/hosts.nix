# Evaluate only the requested host. Never force desktop secrets in public checks.
{ name, spec, host, lib }:
let
  c = host.config;
  home = c.home-manager.users.${spec.username};
  fw = c.networking.firewall;
  ssh = c.services.openssh.settings;
  interactive = ssh.KbdInteractiveAuthentication;
  opens = rules: port: builtins.elem port rules.allowedTCPPorts
    || lib.any (range: range.from <= port && port <= range.to) rules.allowedTCPPortRanges;
  local = spec.desktop != null;
  stateVersions = {
    desktop = "25.05";
    laptop = "26.11";
    vps = "25.05";
    oracle-vps = "26.05";
    racknerd-vps = "26.05";
    "104-vps" = "26.11";
  };
  monitor = { "104-vps" = "relay-monitor"; racknerd-vps = "racknerd-monitor"; };
  tests = {
    system-version = c.system.stateVersion == stateVersions.${name};
    platform = host.pkgs.stdenv.hostPlatform.system == spec.system;
    firewall = fw.enable;
    ssh = c.services.openssh.enable && !ssh.PasswordAuthentication
      && (!interactive || (ssh.UsePAM && !c.security.pam.services.sshd.unixAuth))
      && (if local then ssh.PermitRootLogin == "no"
          else builtins.elem ssh.PermitRootLogin [ "no" "prohibit-password" ]);
    nix-trust = !(builtins.elem "@wheel" c.nix.settings.trusted-users);
    critical-services = lib.all (s: c.systemd.services.${s}.enable or false) spec.criticalServices;
    activation = (c.services.comin.enable or false) == spec.useComin;
  } // lib.optionalAttrs spec.useComin {
    comin-metrics = let exporter = c.services.comin.exporter; in
      exporter.listen_address == "127.0.0.1" && exporter.port == 4243
      && !exporter.openFirewall && !(opens fw exporter.port)
      && lib.all (rules: !(opens rules exporter.port)) (builtins.attrValues fw.interfaces);
    comin-acceptance = let
      service = c.systemd.services.comin-acceptance;
      timer = c.systemd.timers.comin-acceptance;
    in c.services.comin.postDeploymentCommand != null && service.enable && timer.enable
      && builtins.elem "timers.target" timer.wantedBy
      && service.serviceConfig.Type == "oneshot"
      && service.serviceConfig.NoNewPrivileges;
    comin-target = c.systemd.services.comin.enable
      && map (r: { inherit (r) name url; branch = r.branches.main.name; }) c.services.comin.remotes == [{
        name = "origin";
        url = "https://github.com/fymen/play-with-nixOS.git";
        branch = "deploy/${name}";
      }];
  } // lib.optionalAttrs spec.useHomeManager {
    home-version = home.home.stateVersion == "25.05";
  } // lib.optionalAttrs (name == "desktop") {
    desktop = home.wayland.windowManager.hyprland.enable && c.modules.theme.enable;
    editor = home.modules.editors.emacs.enable && !home.services.emacs.enable
      && builtins.elem home.programs.emacs.package home.home.packages;
    exit-node = !home.modules.desktop.hyprland.suspendOnIdle
      && builtins.elem "--advertise-exit-node" c.services.tailscale.extraSetFlags;
    laptop-ssh = let remote = home.programs.ssh.settings."laptop mylaptop".data; in
      remote.hostname == "laptop" && remote.user == "oscar"
      && lib.hasSuffix "/bin/tailscale nc laptop %p" remote.proxyCommand
      && remote.hostKeyAlias == (import ../migration/artifacts.nix).laptopAlias && remote.strictHostKeyChecking == "yes"
      && !remote.updateHostKeys;
    theme = import ./themes.nix { inherit lib; };
    data-mounts = let
      bind = target: source:
        let fs = c.fileSystems."${home.home.homeDirectory}/${target}"; in
        fs.device == "/data/${source}" && builtins.elem "bind" fs.options
        && builtins.elem "x-systemd.requires-mounts-for=/data" fs.options;
    in builtins.hasAttr "/data" c.fileSystems
      && lib.all (part: bind ".local/share/strata-qwen4/${part}" "models/strata-qwen4/${part}") [ "models" "packs" ]
      && lib.all (part: let path = "projects/anime/martial-motion/${part}"; in bind path path) [ "generated" "archive" ];
  } // lib.optionalAttrs (name == "laptop") {
    plasma = c.services.desktopManager.plasma6.enable && !spec.useStylix;
    terminal-editor = !home.programs.emacs.enable && builtins.elem host.pkgs.emacs-nox home.home.packages;
    boot-only = let remote = builtins.head c.services.comin.remotes; in
      spec.ci == "boot" && spec.useComin && !spec.allowSystemSubstitutes
      && c.services.comin.hostname == name && c.networking.hostName == name
      && remote.branches.main.operation == "boot" && remote.branches.testing.name == ""
      && c.boot.loader.grub.enable && c.boot.loader.grub.configurationLimit >= 2;
    read-cache = builtins.elem "https://fymen.cachix.org?priority=60" c.nix.settings.substituters
      && builtins.elem "fymen.cachix.org-1:9wkRG9Fo1/Nohq48Duqa+NnJjuKsjAvgNhTX+/PsVnY=" c.nix.settings.trusted-public-keys
      && lib.any (lib.hasPrefix "cache.nixos.org-1:") c.nix.settings.trusted-public-keys
      && !(c.nix.settings ? post-build-hook);
    media = c.services.samba.enable && c.services.jellyfin.enable
      && c.networking.networkmanager.enable && !c.networking.nftables.enable
      && !(builtins.elem "wlp1s0" fw.trustedInterfaces)
      && !(lib.any (opens fw) [ 445 8096 ])
      && lib.all (iface: !(opens fw.interfaces.${iface} 445)
        && ((opens fw.interfaces.${iface} 8096) == (iface == "tailscale0"))) (builtins.attrNames fw.interfaces)
      && builtins.hasAttr "tailscale0" fw.interfaces
      && lib.hasInfix "laptop-media-firewall" fw.extraCommands
      && lib.all (t: lib.any (d: d.type == t && lib.hasInfix "laptop-media-firewall" (toString d.source))
        c.networking.networkmanager.dispatcherScripts) [ "basic" "pre-up" "pre-down" ];
  } // lib.optionalAttrs (builtins.hasAttr name monitor) {
    private-monitor = let unit = c.systemd.services.${monitor.${name}}.serviceConfig; in
      unit.DynamicUser && unit.IPAddressDeny == "any" && unit.IPAddressAllow == "localhost"
      && !(lib.any (opens fw) [ 9091 9092 ]);
  };
  failures = builtins.attrNames (lib.filterAttrs (_: ok: !ok) tests);
in
if failures != [] then
  throw "${name} failed checks: ${lib.concatStringsSep ", " failures}"
else {
  drv = c.system.build.toplevel.drvPath;
  checks = builtins.attrNames tests;
}
