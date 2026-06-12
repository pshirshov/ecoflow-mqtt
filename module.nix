{ config, lib, pkgs, ... }:

let
  cfg = config.services.ecoflow-mqtt;
  jsonFormat = pkgs.formats.json { };
in
{
  options.services.ecoflow-mqtt = {
    enable = lib.mkEnableOption "the EcoFlow Delta 3 Plus -> MQTT bridge daemon";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.ecoflow-mqtt;
      defaultText = lib.literalExpression "pkgs.ecoflow-mqtt";
      description = "The ecoflow-mqtt package to run.";
    };

    settings = lib.mkOption {
      type = jsonFormat.type;
      default = { };
      example = lib.literalExpression ''
        {
          address = "AA:BB:CC:DD:EE:FF";
          user_id = "YOUR_ECOFLOW_USER_ID";
          mqtt.host = "localhost";
        }
      '';
      description = ''
        Bridge configuration, serialized to JSON and passed to the daemon via
        --config. See config.example.json for the full schema.

        Note: this file is world-readable in the Nix store. For secrets (MQTT
        password) set {option}`services.ecoflow-mqtt.configFile` to a file
        managed out-of-band (e.g. via sops-nix / agenix) instead.
      '';
    };

    configFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = ''
        Path to a config.json to use verbatim. Overrides
        {option}`services.ecoflow-mqtt.settings` when set; use this to keep
        secrets out of the Nix store.
      '';
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "ecoflow-mqtt";
      description = "User account under which the daemon runs.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.configFile != null
          || (cfg.settings ? address && cfg.settings ? user_id);
        message = "services.ecoflow-mqtt: set configFile, or settings.address and settings.user_id.";
      }
    ];

    users.users.${cfg.user} = {
      isSystemUser = true;
      group = cfg.user;
      # BLE access goes through BlueZ over D-Bus; no extra groups needed.
    };
    users.groups.${cfg.user} = { };

    systemd.services.ecoflow-mqtt = {
      description = "EcoFlow Delta 3 Plus -> MQTT bridge";
      after = [ "network.target" "bluetooth.service" ];
      wants = [ "bluetooth.service" ];
      wantedBy = [ "multi-user.target" ];

      serviceConfig =
        let
          configPath =
            if cfg.configFile != null
            then cfg.configFile
            else jsonFormat.generate "ecoflow-mqtt-config.json" cfg.settings;
        in
        {
          ExecStart = "${lib.getExe cfg.package} --config ${configPath}";
          User = cfg.user;
          Group = cfg.user;
          Restart = "always";
          RestartSec = 10;

          # Hardening; the daemon only needs network + D-Bus (BlueZ).
          NoNewPrivileges = true;
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateTmp = true;
          ProtectControlGroups = true;
          ProtectKernelModules = true;
          ProtectKernelTunables = true;
          RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" "AF_INET6" "AF_BLUETOOTH" ];
          RestrictNamespaces = true;
          LockPersonality = true;
        };
    };
  };
}
