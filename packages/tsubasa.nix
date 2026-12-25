{pkgs}: let
  version = "310.34";
  package = pname: exe: hash:
    pkgs.stdenvNoCC.mkDerivation {
      inherit pname version;
      src = pkgs.fetchurl {
        url = "https://github.com/AFK-in-RL/${pname}/releases/download/v${version}/${pname}-${version}-linux-amd64.tar.gz";
        inherit hash;
      };
      dontConfigure = true;
      dontBuild = true;
      dontStrip = true;
      installPhase = ''
        install -Dm755 ${exe} "$out/bin/${exe}"
        install -Dm644 -t "$out/share/doc/${pname}" LICENSE NOTICE THIRD-PARTY-LICENSES.txt
      '';
      meta = {
        mainProgram = exe;
        platforms = ["x86_64-linux"];
        license = {
          shortName = "PolyForm-Noncommercial-1.0.0";
          free = false;
          redistributable = true;
        };
      };
    };
in {
  server = package "tsubasa" "tsubasa-tun" "sha256-h7T4BiZHkNra7trZ3L+Uh9AwvJmrKbQ6WPDg1zvBiJs=";
  client = package "yamabiko" "yamabiko" "sha256-IrzMNLGiSPUeYRl7P7VTWiTMFXYr6ktlyCXypvF9kq0=";
}
