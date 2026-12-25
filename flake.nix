{
  description = "nixos-servers local candidates";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    home-manager.url = "github:nix-community/home-manager";
    home-manager.inputs.nixpkgs.follows = "nixpkgs";
    disko = {
      url = "https://codeload.github.com/nix-community/disko/tar.gz/2e99380b326b8007a24c3ab27551a9de8c652e1c";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    agenix = {
      url = "github:ryantm/agenix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    comin = {
      url = "github:nlewo/comin";
      inputs.nixpkgs.follows = "nixpkgs";
    };

  };

  outputs = { nixpkgs, home-manager, ... } @inputs:
    let
      # Share non-secret host metadata with the offline planner and Make.
      hosts = builtins.fromJSON (builtins.readFile ./inventory/hosts.json);
      mkHost = hostname: {
        system, username, useHomeManager, useStylix, useAgenix,
        allowSystemSubstitutes, useComin, ci, ...
      }:
        nixpkgs.lib.nixosSystem {
          inherit system;
          specialArgs = {
            inherit system inputs username;
            host = hostname;
          };
          modules = [
            ./hosts/${hostname}/configuration.nix
          ]
          ++ nixpkgs.lib.optionals allowSystemSubstitutes [
            # Reuse complete systems published by the VPS cache workflow.
            { system.systemBuilderArgs.allowSubstitutes = true; }
          ]
          ++ nixpkgs.lib.optionals useComin [
            inputs.comin.nixosModules.comin
            ./system/comin-acceptance.nix
            {
              services.comin = {
                enable = true;
                exporter = {
                  listen_address = "127.0.0.1";
                  port = 4243;
                  openFirewall = false;
                };
                remotes = [{
                  name = "origin";
                  url = "https://github.com/fymen/play-with-nixOS.git";
                  branches = {
                    main = {
                      name = "deploy/${hostname}";
                      operation = if ci == "boot" then "boot" else "switch";
                    };
                  } // nixpkgs.lib.optionalAttrs (ci == "boot") {
                    # Never let the default testing branch activate a live session.
                    testing.name = "";
                  };
                }];
              };
            }
          ]
          ++ nixpkgs.lib.optionals useStylix [
            inputs.stylix.nixosModules.stylix
          ]
          ++ nixpkgs.lib.optionals useAgenix [
            inputs.agenix.nixosModules.default
          ]
          ++ nixpkgs.lib.optionals useHomeManager [
            home-manager.nixosModules.home-manager
            {
              home-manager.extraSpecialArgs = {
                inherit username inputs;
                host = hostname;
              };
              home-manager.useGlobalPkgs = true;
              home-manager.useUserPackages = true;
              home-manager.backupFileExtension = "hm_backup";
              home-manager.users.${username} = import ./hosts/${hostname}/home.nix;
            }
          ];
        };
    in
    {
      lib.migration = import ./checks/migration.nix {
        inherit hosts;
        baseline = builtins.fromJSON (builtins.readFile ./migration/baseline.json);
      };
      nixosConfigurations = builtins.mapAttrs mkHost hosts;
      lib.hostChecks = builtins.mapAttrs (name: spec: import ./checks/hosts.nix {
        inherit name spec;
        inherit (nixpkgs) lib;
        host = inputs.self.nixosConfigurations.${name};
      }) hosts;

      lib.publicHostChecks = inputs.self.lib.hostChecks;
      packages.x86_64-linux = let pkgs = nixpkgs.legacyPackages.x86_64-linux; in {
        inherit (pkgs) gitleaks;
        relay-tools = pkgs.buildEnv {
          name = "relay-tools";
          paths = [ pkgs.python3 pkgs.age pkgs.openssl.bin pkgs.qrencode ];
          pathsToLink = [ "/bin" ];
        };
      };
      devShells.x86_64-linux.default = let pkgs = nixpkgs.legacyPackages.x86_64-linux; in
        pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [ ps.defusedxml ps.requests ]))
            pkgs.gitleaks pkgs.gnumake pkgs.actionlint
          ];
        };
    };
}
