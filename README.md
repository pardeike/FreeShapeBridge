# FreeShapeBridge

**Give your AI agent the controls to FreeShape.** Describe a part in chat and
watch it take shape in your FreeShape window. Ask for a thicker base or a
different hole size, then open the model and edit the dimensions yourself.

[GABS](https://github.com/pardeike/GABS) connects your agent to FreeShape.
GABS starts the app and gives your agent the tools to work in it. FreeShapeBridge
is the plugin that makes those tools available. Your agent can build editable
parts, work with assemblies and drawings, and export STEP or STL files.

> Check whether the lid clears all four mounting posts by at least 0.2 mm.
> If the posts are too tall, shorten them and measure the gap again.

In our [enclosure test](docs/capabilities.md#what-the-tests-prove), the
posts went 0.5 mm into the lid. Changing one dimension left 0.25 mm
of clearance. The lid still rested on the rim.

Prefer to see only the result? [Run FreeShape in the background](docs/guide.md#model-without-a-desktop-window)
and ask your agent to open the saved model when you want to inspect it.

Try a design that needs more than one session.

> Make a rounded earbud case, 62 × 48 × 28 mm. Use two solids with a seam
> at 14 mm. Loft the lid and save the editable model. Show me a preview.

After restarting, ask your agent to reopen the file, raise only the lid
by 2 mm and export both parts. [See how the bridge checks the result](docs/capabilities.md#what-the-tests-prove).

With FreeShape 3.2 you can also ask for a frame cut list, a row of
mounting holes with nut pockets, or a [stress or heat estimate](docs/guide.md#manufacturing-and-simulation).

## Get connected

1. [Install GABS and connect it to your agent](https://github.com/pardeike/GABS/blob/main/docs/AI_CLIENT_SETUP.md).
   Use GABS 1.1.3 or later on Windows.
2. Install FreeShapeBridge. Use the Windows steps below if you run
   `FreeShape.exe`. If you run FreeShape from Python, follow the
   [Python setup](docs/guide.md#install-with-python).
3. Ask your agent to start FreeShape through GABS and make the part below.

Use [FreeShape 3.2](https://github.com/richiewillmott/FreeShape/releases/tag/v3.2.0)
for the walkthrough. FreeShape 2.7 through 3.1 also support it.
On 2.6, start with an empty Part Studio and save the model yourself.

### Set up FreeShape.exe on Windows

1. [Download the plugin ZIP](https://github.com/pardeike/FreeShapeBridge/releases/latest/download/freeshape-gabs-plugin.zip).
   Extract it into a folder such as `C:/CAD/FreeShapeBridge`. Keep
   `freeshape_gabs.py` and `freeshape_gabs_vendor` together in that folder.
   The ZIP includes both Python packages. You don't need a separate Python installation.
2. Create a folder for your models and exports. In your GABS `config.json`,
   add the `freeshape` entry under `games`. Replace the three example paths
   with the executable, the extracted plugin folder, and your model folder.
   If you already use GABS, keep your other entries.

```json
{
  "version": "1.0",
  "games": {
    "freeshape": {
      "id": "freeshape",
      "name": "FreeShape",
      "launchMode": "DirectPath",
      "target": "C:/Apps/FreeShape/FreeShape.exe",
      "env": {
        "FREESHAPE_PLUGINS": "C:/CAD/FreeShapeBridge",
        "FREESHAPE_GABS_AUTOSTART": "1",
        "FREESHAPE_BRIDGE_DIRECTORY": "C:/CAD/Models"
      }
    }
  }
}
```

`FREESHAPE_PLUGINS` selects the plugin folder for this GABS-launched session.
FreeShape loads plugins from that folder in place of its usual plugin folder.

## Make your first part

Ask your agent to make a spacer.

> Start FreeShape through GABS. In a new Part Studio, make a 40 × 20 mm
> rectangle on the Top plane and extrude it 10 mm. Check that you have one
> solid with a volume of 8,000 mm³. Save the editable model as
> `first-part.fshape` and export `first-part.stl`.

You should see the block in FreeShape and both files in your model folder.
Then try a checked edit.

> Change the existing extrusion to 12 mm. Before committing, verify that
> the volume will be 9,600 mm³. Show me the change in volume.

The same feature should update in FreeShape. The volume should increase
by 1,600 mm³. The saved files still contain the original block until you
save the model again and export a new STL.

If your agent can see GABS but cannot find FreeShape, ask it to run
`games_list` and check that the configured ID is `freeshape`.

## Get updates

On [GitHub](https://github.com/pardeike/FreeShapeBridge), choose **Watch → Custom → Releases**.
FreeShape shows the installed version under **Document → Plugins → Manage plugins**.
To update the Windows bundle, close FreeShape and replace both `freeshape_gabs.py`
and `freeshape_gabs_vendor` with the contents of the new ZIP.

[Verify a design](docs/guide.md#verify-a-design-through-gabs) · [Setup and tool reference](docs/guide.md) · [MIT license](LICENSE)
