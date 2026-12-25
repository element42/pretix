# Element42's fork of pretix, built the way nixos-config builds the shop's
# pretix (its nixpkgs, the shop's plugin, the service fees), but from this source.
{
  description = "Element42's pretix fork: package, tests and preview";

  inputs = {
    # nixos-config's nixpkgs, whose pretix package builds this source.
    nixpkgs.url = "github:NixOS/nixpkgs/c555305170f8bdcc9d420912c04cdf3d6d61d08c";
    # The shop the fork serves, Nachtschaft's: its plugin and website, for
    # the preview and the plugin package. lib.withFork uses neither.
    plugin = {
      url = "git+ssh://git@code.e42.nl:2222/nachtschaft/pretix-plugin.git?ref=main";
      flake = false;
    };
    website = {
      url = "git+ssh://git@code.e42.nl:2222/nachtschaft/website.git?ref=master";
      flake = false;
    };
  };

  outputs =
    {
      nixpkgs,
      plugin,
      website,
      ...
    }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      source = pkgs.lib.cleanSourceWith {
        src = ../.;
        filter = path: _: !(pkgs.lib.hasPrefix (toString ../. + "/element42") (toString path));
      };
      # This source's own version: nixpkgs' pretix may be of another release.
      version = builtins.head (
        builtins.match ".*__version__ = \"([^\"]+)\".*" (builtins.readFile ../src/pretix/__init__.py)
      );
      # A pretix package built from this source: its shop stylesheet is
      # compiled from Tailwind (shop.css) before the package is built.
      # nixos-config applies it to its own pretix through lib.withFork.
      withFork =
        pretixPackage:
        pretixPackage.overridePythonAttrs (old: {
          inherit version;
          src = source;
          # pretix's own suite runs in CI; the packages need the build.
          doCheck = false;
          nativeBuildInputs = (old.nativeBuildInputs or [ ]) ++ [ pkgs.tailwindcss_4 ];
          preBuild = (old.preBuild or "") + ''

            tailwindcss --input src/pretix/presale/styles/shop.css \
              --output src/pretix/static/pretixpresale/shop/shop.build.css --minify
          '';
        });
      fork = withFork pkgs.pretix;
      shopPlugin = (pkgs.pretix.python.pkgs.callPackage "${plugin}/default.nix" {
        inherit website;
        # Other inputs (tailwindcss_4, which older plugin branches take)
        # come from nixpkgs through callPackage.
        inherit (pkgs) pretix;
      }).overridePythonAttrs (_: { doCheck = false; });
    in
    {
      packages.${system} = {
        # This source's pretix with pytest and pretix's test dependencies:
        # element42/test.sh runs src/tests against it under eos's memory
        # cap, which a test run inside a Nix build would escape (OPS-4).
        testenv = pkgs.pretix.python.withPackages (
          ps:
          [
            (ps.toPythonModule fork)
          ]
          ++ (with ps; [
            pytest
            pytest-xdist
            pytest-mock
            pytest-django
            pytest-asyncio
            pytest-rerunfailures
            freezegun
            fakeredis
            responses
            pypdfium2
          ])
        );
        pretix = fork;
        plugin = shopPlugin;
        preview = withFork (
          pkgs.pretix.override {
            plugins = [
              shopPlugin
              pkgs.pretix.plugins.servicefees
            ];
          }
        );
      };
      lib = { inherit withFork; };
    };
}
