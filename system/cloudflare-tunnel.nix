{
  lib,
  pkgs,
  credential,
  description,
  after ? [ ],
  metricsAddress ? null,
  hardening ? true,
}:
let
  metrics = lib.optionalString (metricsAddress != null) " --metrics ${metricsAddress}";
in
{
  inherit description;
  wantedBy = [ "multi-user.target" ];
  wants = [ "network-online.target" ];
  after = [ "network-online.target" ] ++ after;
  restartTriggers = [ credential.file ];

  serviceConfig = {
    DynamicUser = true;
    LoadCredential = "token:${credential.path}";
    ExecStart = "${lib.getExe pkgs.cloudflared} tunnel --no-autoupdate --protocol auto${metrics} run --token-file \${CREDENTIALS_DIRECTORY}/token";
    Restart = "on-failure";
    RestartSec = 5;
  } // lib.optionalAttrs hardening {
    NoNewPrivileges = true;
    ProtectSystem = "strict";
    ProtectHome = true;
    PrivateTmp = true;
  };
}
