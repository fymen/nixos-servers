{
  description = "nixos-servers offline migration checks";
  inputs = { };
  outputs = { self }: {
    lib.migration = import ./checks/migration.nix {
      hosts = builtins.fromJSON (builtins.readFile ./inventory/hosts.json);
      baseline = builtins.fromJSON (builtins.readFile ./migration/baseline.json);
    };
  };
}
