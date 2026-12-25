{ hosts, baseline }:
let
  expected = {
    "104-vps" = { ci = "publish"; desktop = null; stateVersion = "26.11"; };
    "oracle-vps" = { ci = "publish"; desktop = null; stateVersion = "26.05"; };
    "racknerd-vps" = { ci = "publish"; desktop = null; stateVersion = "26.05"; };
    "vps" = { ci = "cache"; desktop = null; stateVersion = "25.05"; };
  };
  names = builtins.attrNames expected;
  valid = name:
    let
      host = hosts.${name};
      ref = baseline.hosts.${name};
      role = expected.${name};
      managed = builtins.elem role.ci [ "boot" "publish" ];
      required = [ "activation" "system-version" "ssh" "firewall" "critical-services" "nix-trust" ]
        ++ (if managed then [ "comin-acceptance" "comin-metrics" "comin-target" ] else [ ])
        ++ (if role.ci == "boot" then [ "boot-only" "read-cache" ] else [ ]);
    in
    host.system == "x86_64-linux"
    && host.desktop == role.desktop
    && host.ci == role.ci
    && host.stateVersion == role.stateVersion
    && host.useComin == managed
    && host.allowSystemSubstitutes == (role.desktop == null)
    && host.useHomeManager == (builtins.elem name [ "oracle-vps" "vps" ])
    && host.useStylix == false
    && host.useAgenix == (builtins.elem name [ "104-vps" "oracle-vps" "racknerd-vps" ])
    && builtins.match "[0-9a-f]{40}" ref.tree != null
    && builtins.match "[0-9a-f]{64}" ref.drvSha256 != null
    && builtins.all (check: builtins.elem check ref.checks) required;
in
assert baseline.schema == 1;
assert baseline.source.repository == "fymen/play-with-nixOS";
assert baseline.source.commit == "63880d9c1d3d1feaca1e78394267d253bb081654";
assert names == builtins.attrNames hosts && names == builtins.attrNames baseline.hosts;
assert builtins.all valid names;
{
  inherit names;
  inherit (baseline.source) commit;
  mode = "offline";
  deploymentEnabled = false;
}
