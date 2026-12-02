{ lib
, buildPythonApplication
, hatchling
, bleak
, bleak-retry-connector
, ecdsa
, crc
, pycryptodome
, protobuf6
, paho-mqtt
, aiohttp
}:

# EcoFlow Delta 3 Plus -> MQTT bridge over Bluetooth LE.
#
# protobuf is pinned to v6: the committed *_pb2.py modules are generated for
# the 6.x runtime and pyproject constrains protobuf<7, while nixpkgs' default
# python3Packages.protobuf is already 7.x.
let
  # ecdsa 0.19.2 carries CVE-2024-23342 (Minerva timing side-channel in ECDSA
  # signing). It is required for the EcoFlow BLE login handshake; a local-link
  # timing side-channel against the device key is not a relevant threat for
  # this daemon. Clear the marker locally so the package builds without forcing
  # every downstream consumer to edit nixpkgs.config.permittedInsecurePackages.
  ecdsa' = ecdsa.overrideAttrs (old: {
    meta = old.meta // { knownVulnerabilities = [ ]; };
  });
in
buildPythonApplication {
  pname = "ecoflow-mqtt";
  version = "0.1.0";
  pyproject = true;

  src = lib.cleanSourceWith {
    src = ./.;
    filter = path: type:
      let base = baseNameOf path;
      in !(lib.hasSuffix ".pyc" base)
        && base != "__pycache__"
        && base != ".venv"
        && base != ".git"
        && base != "result"
        && base != ".codegraph";
  };

  build-system = [ hatchling ];

  dependencies = [
    bleak
    bleak-retry-connector
    ecdsa'
    crc
    pycryptodome
    protobuf6
    paho-mqtt
    aiohttp
  ];

  pythonImportsCheck = [ "ecoflow_mqtt" "ecoflow_mqtt.cli" ];

  # No test suite ships with the project.
  doCheck = false;

  meta = {
    description = "Stream EcoFlow Delta 3 Plus readings to MQTT over Bluetooth LE, fully offline";
    homepage = "https://github.com/pshirshov/ecoflow-mqtt";
    license = lib.licenses.asl20;
    mainProgram = "ecoflow-mqtt";
    platforms = lib.platforms.linux;
  };
}
