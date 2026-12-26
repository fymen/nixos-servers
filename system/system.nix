{
  pkgs,
  lib,
  ...
}: {
  users.defaultUserShell = pkgs.bashInteractive;
  programs.zsh.enable = false;

  nix = {
    settings.substituters = [
      "https://mirrors.tuna.tsinghua.edu.cn/nix-channels/store?priority=10"
      "https://fymen.cachix.org?priority=60"
    ];
    settings.trusted-public-keys = [
      "fymen.cachix.org-1:9wkRG9Fo1/Nohq48Duqa+NnJjuKsjAvgNhTX+/PsVnY="
    ];
    # settings.substituters = [ "https://mirror.nju.edu.cn/nix-channels/store" ];
    settings.experimental-features = ["nix-command" "flakes"];
    settings.auto-optimise-store = true;

    gc = {
      automatic = true;
      dates = "weekly";
      options = "--delete-older-than 7d";
    };
  };
}
