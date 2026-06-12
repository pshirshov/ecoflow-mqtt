{
  description = "EcoFlow Delta 3 Plus -> MQTT bridge over Bluetooth LE (offline / field-ready)";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f system);
      pkgsFor = system: import nixpkgs {
        inherit system;
        overlays = [ self.overlays.default ];
      };
    in
    {
      overlays.default = final: prev: {
        ecoflow-mqtt = final.python3Packages.callPackage ./package.nix { };
      };

      packages = forAllSystems (system:
        let pkgs = pkgsFor system;
        in {
          inherit (pkgs) ecoflow-mqtt;
          default = pkgs.ecoflow-mqtt;
        });

      apps = forAllSystems (system:
        let pkgs = pkgsFor system;
        in {
          default = {
            type = "app";
            program = "${pkgs.lib.getExe pkgs.ecoflow-mqtt}";
          };
          ecoflow-mqtt = {
            type = "app";
            program = "${pkgs.ecoflow-mqtt}/bin/ecoflow-mqtt";
          };
          ecoflow-read = {
            type = "app";
            program = "${pkgs.ecoflow-mqtt}/bin/ecoflow-read";
          };
        });

      devShells = forAllSystems (system:
        let pkgs = pkgsFor system;
        in {
          default = pkgs.mkShell {
            inputsFrom = [ pkgs.ecoflow-mqtt ];
            packages = [ pkgs.uv pkgs.ruff ];
          };
        });

      nixosModules.default = { ... }: {
        imports = [ ./module.nix ];
        nixpkgs.overlays = [ self.overlays.default ];
      };

      formatter = forAllSystems (system: (pkgsFor system).nixpkgs-fmt);
    };
}
