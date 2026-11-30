<!--
Copyright © 2026 frozenmartini.
This README is not licensed under the MIT License.
See NOTICE.md for permitted uses.
-->

<center>

<p align="center">
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/banner-mark.png" width="150" alt="Kohler Anthem Plus">
</p>

<h1 align="center">Kohler Anthem Plus</h1>

<p align="center">
  Home Assistant integration for <b>Kohler Digital Anthem</b> and <b>Anthem+</b> shower systems.
</p>

<p align="center">
  <a href="https://analytics.home-assistant.io/"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&amp;query=%24.kohler_anthem_plus.total&amp;label=installs&amp;logo=home-assistant&amp;color=41BDF5" alt="Installs"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2025.11%2B-41BDF5" alt="Home Assistant 2025.11 or later">
  <img src="https://img.shields.io/badge/source%20code-MIT-green" alt="Source code: MIT">
</p>

<p align="center">
  <sub>Unofficial. Not affiliated with or endorsed by Kohler.</sub>
</p>

</center>


<table align="center" cellpadding="6">
<tr>
<th width="50%"><h3>Anthem</h3><sub>THE VALVE CARD</sub></th>
<th width="50%"><h3>Anthem Plus</h3><sub>THE CONTROLLER CARD</sub></th>
</tr>

<tr>
<td colspan="2" align="center">
<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/readme-hero/hero-dark-nohead.svg"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/readme-hero/hero-light-nohead.svg" width="702" alt="Left, Anthem: the Konnect app's Anthem screen with Home Assistant's Anthem valve card over it: status, shower switch, favourite, outlets 1 to 3 and the zone 1 temperature. Right, Anthem Plus: the Konnect app's Anthem Plus screen with Home Assistant's controller card over it: music, shower, favourite, outlets and the zone 1 temperature."></picture>
</td>
</tr>

<tr>
<td valign="top" width="50%">
<b>HIGHLIGHTS</b><br><br>

<b>Per-outlet switches and live temperature</b><br>
Every outlet on your valve is its own switch in Home Assistant, and each zone has its own
temperature. Flip a switch or change the temperature and the shower changes right away.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#anthem-valve">Every entity, with what it does →</a>
<br><br>
<b>Custom shower command</b><br>
One action that starts the shower the way you want it: which outlets, and what temperature.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#kohler_anthem_pluscustom_shower">The full guide, with examples →</a>
<br><br>
<b>No pausing warm-up</b><br>
Warm-up is the valve's pre-heat. It runs the water until it reaches temperature, then <b>pauses</b>
it, so the shower is ready when you step in. If nobody resumes it within two minutes, the valve turns
the shower off.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#kohler_anthem_pluscustom_shower">The full guide, with examples →</a>
<br><br>
<b>Endless Shower</b><br>
The Anthem valve lets you set a maximum shower duration of up to <b>60 minutes</b>. If you want a
longer shower, you have to turn it back on yourself.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#endless-shower">The Endless Shower guide →</a>
</td>
<td valign="top" width="50%">
<b>HIGHLIGHTS</b><br><br>

<b>Per-outlet and temperature sensors</b><br>
Home Assistant gets a sensor for every outlet and for each zone's temperature. You can't get
these from the Konnect app.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#anthem-controller">Every entity, with what it does →</a>
<br><br>
<b>Start the default shower</b><br>
The <b>Shower</b> switch turns the shower on and off. When you turn it on, it opens the outlets
you set as the controller's default. There is nothing to pick first.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#anthem-controller">Every entity, with what it does →</a>
<br><br>
<b>Stop everything at once</b><br>
When you finish a shower, the Anthem Plus on/off dial only turns off the water. The lights, the
music and the steam stay on until you turn each one off on the touchscreen.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#using-both-together">How the combined system works →</a>
<br><br>
<b>Music, steam and light groups A–C</b><br>
Music, steam and each light group show up as their own sensor, so you can see what's on. They
follow the touchscreen and can't be switched from Home Assistant.<br>
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#light-groups">Light groups, in detail →</a>
</td>
</tr>

<tr>
<td align="center" width="50%"><b>HARDWARE</b><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-valve.svg" width="84" alt="Digital valve"><br>
<sub><b>Digital Valve</b></sub><br>
+<br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-interface.svg" width="135" alt="Anthem interface"><br>
<sub><b>Anthem Interface</b><br>K-28214</sub>
</td>
<td align="center" width="50%"><b>HARDWARE</b><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-valve.svg" width="84" alt="Digital valve"><br>
<sub><b>Digital Valve</b></sub><br>
+<br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-controller.svg" width="123" alt="Anthem Plus system controller"><br>
<sub><b>System Controller</b><br>K-27756</sub><br>
+<br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-interface-plus.svg" width="123" alt="Anthem Plus interface"><br>
<sub><b>Anthem Plus Interface</b><br>K-28214-ASC</sub>
</td>
</tr>
<tr>
<td colspan="2">

<h3 id="both-systems" align="center">Install both systems together<br>for the ultimate control experience</h3>

</td>
</tr>

<tr>
<td valign="top" width="50%">
<b>Anthem brings</b>
<ul>
<li>Turn any outlet on or off.</li>
<li>Set each zone's temperature.</li>
</ul>
</td>
<td valign="top" width="50%">
<b>Anthem Plus brings</b>
<ul>
<li>See when the lights or music are on.</li>
<li>Start the shower or a favourite.</li>
</ul>
</td>
</tr>

<tr>
<td colspan="2">

<p>The valve has two ports. Plug the Anthem Plus system into one and an Anthem touchscreen into the other, and both control the same shower.</p>

<p align="center">
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-combo.svg" width="483" alt="Anthem Plus interface plus system controller plus Anthem interface">
<br>
<sub><b>Anthem Plus System</b>&emsp;+&emsp;<b>Anthem Interface</b></sub>
</p>

<p>Together, Home Assistant has all of it on one dashboard.</p>

<p align="center">
<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/readme-d3f/combined-card-dark.svg"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/readme-d3f/combined-card-light.svg" width="374" alt="One Home Assistant dashboard card for the combined system. From the Anthem Plus controller: the Favourite dropdown, Lights on, Music on. From the Anthem valve: a switch for each of outlets 1 to 3 and the zone 1 temperature slider at 102 °F."></picture>
</p>

<p>Home Assistant shows two devices: the valve and the controller.</p>

<p>⚠️ Kohler does not officially support this setup.</p>

<details><summary><ins>Details</ins></summary>

<h4>How it fits together</h4>

<p>An Anthem shower is a digital valve with a touchscreen plugged into it. The valve connects to your Wi-Fi, and the Konnect app and Home Assistant control the shower through it.</p>

<p>Anthem Plus uses the same valve, but puts a System Controller between the valve and the touchscreen. The controller is where the music, lights and steam plug in, and it has its own Wi-Fi.</p>

<p>The valve has two ports. They can take two Anthem touchscreens, or, in an Anthem Plus system, one of them takes the System Controller. It turns out an Anthem touchscreen plugged into the other port still works, so the two systems run together.</p>

<p>Both touchscreens do the same job: they show the shower and let you control it. The Anthem Plus one just adds lights, music and steam.</p>

<p><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/readme-d3f/system-anim-dark.svg"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/readme-d3f/system-anim-light.svg" width="374" alt="Animation. The valve and the System Controller each reach the Kohler Konnect cloud over Wi-Fi. The Anthem touchscreen plugs into valve port 1 and the System Controller into port 2. The controller adds music, lights, steam and the Anthem Plus touchscreen. A tap on the Anthem touchscreen starts the water at the valve, and the Anthem Plus touchscreen shows the shower on. A tap on the Anthem Plus touchscreen stops it, and the Anthem touchscreen follows."></picture></p>

<h4>What it's like to use</h4>

<p>Turn the water on at either touchscreen and the other one shows it. They can't disagree, because there is only one valve behind them.</p>

<p>The settings are separate, though. The valve and the controller each remember their own default shower and their own favourites, so the two screens can start different showers. A favourite with music, lights or steam has to be saved on the Anthem Plus side.</p>

<h4>In Home Assistant</h4>

<p>You get two devices, the valve and the controller, each with its own <b>Shower</b> switch and <b>Favourite</b> list. Use the valve to turn on a certain outlet or set the temperature. Use the controller to start a favourite that has music, lights or steam.</p>

<h4>Will running both break my shower?</h4>

<p>No. The valve was built to take commands from both ports, so it doesn't matter that one of them now comes from the controller.</p>

<h4>Before you try it</h4>

<p>The Anthem Plus touchscreen can't put the valve on Wi-Fi. You need an Anthem touchscreen for that, at least once. Afterwards you can unplug it.</p>

<p>Kohler says these two systems can't be used together. They can, and this integration was built on a shower set up this way. But a Kohler update could stop it working one day, and their support won't help with it.</p>



<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#using-both-together">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="real-time-state">Real-time state over MQTT</h3>

<p>Kohler's cloud pushes every change to Home Assistant as it happens. This integration does not poll for state.</p>

<ul>
<li>State updates arrive the moment the shower changes.</li>
<li>Brief events, such as a pause or a quick outlets swap, are never missed.</li>
<li>Automations trigger on the live event itself.</li>
<li>One open MQTT connection replaces repeated poll requests and sign-ins.</li>
<li>Every water control is one cloud API call, and the new state comes back over MQTT.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Why push matters for a shower</h4>

<p>Many integrations ask a device for its state on a timer, often every 10 seconds or longer. Anything that starts and ends between two of those checks goes unseen.</p>

<p>A shower produces plenty of events like that. Someone pauses the water, the system shuts an outlet off, and it restarts a few seconds later. With push, each of those reaches Home Assistant as its own update, in the order it happened.</p>

<p>The source of the change does not matter. You can open an outlet at the touchscreen, adjust the temperature in the Konnect app, or let the shower stop itself. Home Assistant sees the change either way.</p>

<p>Automations benefit the most. The incoming event is the trigger, so an automation starts right away and does not wait for the next scheduled check.</p>

<p>It is also lighter on your network and on Kohler's servers. The integration holds a single connection open and stays quiet until there is something to report. It does not send a stream of requests or sign in again and again.</p>

<h4>How it works</h4>

<p>The integration uses two channels, one for each direction.</p>

<p>Commands are sent through Kohler's Konnect REST API. State comes back through an Azure IoT Hub MQTT stream. Kohler's cloud publishes to that stream whenever the hardware reports a change, and the integration subscribes to it and updates Home Assistant.</p>

<p>The REST API is read for state at only two times: once during setup, and again each time the MQTT connection is re-established. The second read is needed because the broker does not replay any history when a client connects. Without it, the integration would have no state after a reconnect until the hardware next reported something.</p>

<h4>Valve Reachable Online</h4>

<p>A valve that has been silent for 3 hours gets one cheap check, to see whether it is still connected to Kohler's cloud. Every valve message restarts the 3 hours. Turn the sensor off and the check stops.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#how-it-works">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="water-usage">Track your water usage</h3>

<p>One switch adds your shower's water usage to Home Assistant's Energy dashboard. The numbers are Kohler's own, measured by the flow sensor.</p>

<ul>
<li>The first read imports your whole history, back to your first shower.</li>
<li>After that, it updates once a day with one total for each day.</li>
<li>The figures match what the Konnect app shows.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Where to find the switch</h4>

<p>If you have only the Anthem valve, the switch is on the valve. If you have an Anthem Plus controller, use the controller's switch instead.</p>

<h4>What gets imported</h4>

<p>Turning the switch on adds your water usage to Home Assistant's statistics and to the Energy dashboard. The first read brings in every day back to your first shower.</p>

<p>Kohler keeps one total per day and nothing finer. That means there is no figure for a single shower.</p>

<h4>When it updates</h4>

<p>After the first read, the integration reads once a day at 00:05 UTC. It fills in every closed day that is missing. The day in progress is never written.</p>

<p>On every read, the last 7 days are checked again, in case some usage reached Kohler late.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/water_usage.md">Read the water usage guide.</a></p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#water-usage">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="hardware">Supported hardware</h3>

<p>This integration works with Kohler's digital Anthem valve and the Anthem and Anthem+ interfaces. Hardware that is not supported is listed in the details below.</p>

<ul>
<li>The Anthem Digital Valve is supported in all four models: K-28209, K-28210, K-28211 and K-28212.</li>
<li>The Anthem Interface (K-28214) is supported.</li>
<li>The Anthem+ Interface (K-28214-ASC) is supported with the Anthem+ System Controller (K-27756).</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Valve models</h4>

<p>The Kohler Anthem Digital Valve is one unit containing up to two zones, each with up to three outlets.</p>

<table>
<tr><th>Model</th><th>Outlets</th><th>Zone 1</th><th>Zone 2</th></tr>
<tr><td>K-28209</td><td>2</td><td>2</td><td>None</td></tr>
<tr><td>K-28210</td><td>3</td><td>3</td><td>None</td></tr>
<tr><td>K-28211</td><td>4</td><td>2</td><td>2</td></tr>
<tr><td>K-28212</td><td>6</td><td>3</td><td>3</td></tr>
</table>

<p>An installation that does not match one of the four models still works. An unrecognised outlet split produces a usable model rather than an error.</p>

<h4>⚠️ Not supported</h4>

<p>The older DTV systems are a previous generation of Kohler digital showering. They use a different protocol entirely, so nothing here applies to them.</p>

<p>Kohler Duo Control has no Wi-Fi and no Konnect connection, so there is nothing for an integration to talk to.</p>

<p>Kohler sells both a mechanical and a digital product under the Anthem name. Only the digital, network-connected one has an API.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#the-two-products">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="requirements">Requirements</h3>

<p>Three things need to be in place before you install.</p>

<ul>
<li>Home Assistant <b>2025.11</b> or later.</li>
<li>A Kohler Konnect account, with the shower already set up in the Konnect app.</li>
<li>Internet access, because control is cloud-only for both products.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Why internet access is required</h4>

<p>Control is cloud-only for both products. If Kohler's cloud is unreachable, nothing here can turn the shower on or off.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#when-a-device-drops-off-the-cloud">See what happens when the connection drops.</a></p>

<h4>Dependencies</h4>

<p>The only Python dependency is <code>paho-mqtt</code>. It is installed automatically.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#requirements">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="install">Install</h3>

<p>On Home Assistant 2026.11 or newer, install from the Marketplace. On an older version, use HACS, which is covered in the details below.</p>

<p><a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=frozenmartini&amp;repository=kohler-anthem-plus&amp;category=integration"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Open this repository in the Marketplace on your Home Assistant"></a></p>

<ol>
<li>Select the button above, or open <b>Settings</b>, then <b>Marketplace</b>, and search for <b>Kohler Anthem Plus</b>.</li>
<li>Select <b>Install</b>.</li>
<li>Restart Home Assistant.</li>
</ol>

<details><summary><ins>Details</ins></summary>

<h4>If the button does not work</h4>

<p>The button needs <a href="https://my.home-assistant.io/">My Home Assistant</a> set up in your browser. You can skip the button and search in the Marketplace instead.</p>

<h4>If it does not appear in the Marketplace</h4>

<p>Open the ⋮ menu and choose <b>Custom repositories</b>. Paste <code>https://github.com/frozenmartini/kohler-anthem-plus</code> and choose the type <b>Integration</b>. You will be asked to connect GitHub first.</p>

<h4>HACS, for Home Assistant before 2026.11</h4>

<p>Open HACS, search for <b>Kohler Anthem Plus</b>, download it and restart Home Assistant. If it does not appear, open the ⋮ menu in HACS, choose <b>Custom repositories</b>, and add this repository with the type <b>Integration</b>.</p>

<h4>Manual install</h4>

<p>Copy the repository's <code>custom_components/kohler_anthem_plus/</code> directory into the same path in your Home Assistant configuration directory, then restart Home Assistant. The folder name must remain exactly <code>kohler_anthem_plus</code>.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#install">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="setup">Setup</h3>

<p>Setup takes one sign-in. The integration detects your hardware and builds the devices for you.</p>

<ol>
<li>Open <b>Settings</b>, then <b>Devices &amp; Services</b>.</li>
<li>Select <b>Add Integration</b> and search for <b>Kohler Anthem Plus</b>.</li>
<li>Sign in with your Konnect account.</li>
</ol>

<details><summary><ins>Details</ins></summary>

<h4>What the integration detects</h4>

<p>The integration reads your account and works out which hardware you have. That covers the valve model, how the outlets split across zones, and whether a controller is in front of the valve. It then builds the matching devices itself.</p>

<h4>Your password and units</h4>

<p>Your password is exchanged for a token and is never stored. Temperature units follow whatever your Konnect account already uses.</p>

<h4>Changing settings later</h4>

<p>There is no Configure dialog. Every setting that can change after setup is an entity on the device page, where automations and dashboards can reach it too.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#setup">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="automation-examples">Automation examples</h3>

<p>Once the shower is in Home Assistant, it can work together with the rest of your home. Here are six ideas.</p>

<ul>
<li>Start the shower from a wall switch by the door.</li>
<li>Run the exhaust fan for 30 minutes after the shower ends.</li>
<li>Start the shower and the music with one press.</li>
<li>Stop the shower, music, steam and light with one switch.</li>
<li>Dim the bathroom lights when the water reaches temperature.</li>
<li>Fill the bathtub so it is ready when you arrive home.</li>
</ul>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#automation-examples">See how to build each one, with YAML, in the user guide.</a></p>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="known-limitations">Known limitations</h3>

<p>These are the limits to know before you rely on this integration.</p>

<ul>
<li>Control is cloud-only, with no local control path for either product.</li>
<li>A flow setting cannot be held accurately.</li>
<li>Music, lighting and steam are read-only.</li>
<li>The valve takes one command at a time.</li>
<li>The API is undocumented, and Kohler can change it without notice.</li>
<li>The integration has been tested on specific firmware.</li>
<li>Anthem Plus firmware 3.13 can end a favourite early and leave the water running.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Flow control</h4>

<p>Both interfaces overwrite the flow limits with their own calibration. A flow setting therefore cannot be held accurately, either by this integration or by the Konnect app.</p>

<h4>Music, lighting and steam</h4>

<p>The controller reports music, lighting and steam as state only. To drive them, activate a favourite that includes them. This is the limit of what Konnect exposes, not of what the hardware can do.</p>

<h4>One valve command at a time</h4>

<p>The valve reports a command back about a second after accepting it, and the next command is built from that report. Two valve commands sent inside that second undo each other, because the second one closes what the first opened. The failure mode is water off, never water on.</p>

<p>With the valve's warm-up off, a delay of about 3 seconds between valve actions is enough. With warm-up on, no delay makes a two-step automation work.</p>

<p>When an automation needs to open an outlet and set a temperature, send everything in one command with the <a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#kohler_anthem_pluscustom_shower">Custom shower action</a>.</p>

<h4>Tested firmware</h4>

<p>The Anthem Plus controller was tested on 3.13, and on 2.88 before it. The Anthem valve was tested on 00.74, with valve body 10.</p>

<p>A Kohler firmware update can change behaviour, and 3.13 did.</p>

<h4>Favourites on firmware 3.13</h4>

<p>This is a Kohler bug. The controller drops a running favourite at an unpredictable moment, anywhere from seconds to minutes in, and leaves the water running. The Favourite dropdown follows the touchscreen back to Off.</p>

<p>The water then runs until you stop it, or until the valve reaches its own run-time limit.</p>

<h4>No warranty</h4>

<p>This is an unofficial, community-built integration, reverse-engineered from Kohler's cloud protocol. It is not a supported product, and it comes with no warranty of any kind. Anything that can run water deserves that caution.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#known-limitations">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="contributing">Contributing</h3>

<p>Reports from different hardware are the most useful thing anyone can contribute. Two files make a report diagnosable.</p>

<ul>
<li><b>Download diagnostics</b> produces one report of your whole installation.</li>
<li><b>Report Log</b> captures every raw MQTT message and the integration's own decision records.</li>
<li>Check both files before sharing, because they carry device identifiers and show when the shower was used.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Download diagnostics</h4>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#diagnostics">Download diagnostics</a> is on the integration card and on both device pages. It produces one JSON report of the whole installation, with credentials and account identity redacted.</p>

<p>On anything other than a K-28212, this is the single most useful file you can send.</p>

<h4>Report Log</h4>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#the-report-log-switch">Report Log</a> is a switch on both device pages. It captures every raw MQTT message and the integration's own decision records, which are the run-time cutoff and warm-up trails.</p>

<p>Turn the switch on before you reproduce the problem, and turn it off afterwards to end the capture.</p>

<p>Each switch-on creates one file. The file continues across a Home Assistant restart, so a problem that only appears after a restart stays one piece of evidence.</p>

<h4>Before you share</h4>

<p>The reports folder lives inside the integration, so updating or reinstalling the integration deletes it. Move any files you want to keep before you update.</p>

<h4>Sending your report</h4>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/issues">Open an issue on GitHub</a> and attach both files.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#contributing">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="documentation">Documentation</h3>

<p>There are two places to read more. The full guide is for using the integration, and the protocol reference is for understanding how it works.</p>

<ul>
<li><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md">The full guide</a> covers everyday use, from entities to troubleshooting.</li>
<li><a href="https://github.com/frozenmartini/kohler-anthem-plus/tree/main/docs">docs/</a> is a complete protocol reference, not just integration notes.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>The full guide</h4>

<p>The full guide covers every entity, the <code>custom_shower</code> and <code>send_valve_hex</code> actions, each feature in detail, automation examples and troubleshooting.</p>

<h4>The protocol reference</h4>

<p>The reference covers the valve command word byte by byte, both REST APIs, the MQTT message catalogue, and case studies that work real showers through message by message.</p>

<p>Start with <a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/architecture.md">docs/architecture.md</a> for the two-device model.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#documentation">Full details in the user guide →</a></p>

</details>

</td>
</tr>

<tr>
<td colspan="2">

<h3 id="licence-and-trademarks">License and trademarks</h3>

<p>This integration was written independently. Its source code is licensed separately from its documentation and branding.</p>

<ul>
<li>Two community projects came before this one, <a href="https://github.com/kenyonj/kohler-konnect-ha">kohler-konnect-ha</a> and <a href="https://github.com/yon/kohler-anthem">kohler-anthem</a>, and this integration shares no code with either.</li>
<li>The <a href="./LICENSE">source code for this project is licensed under the MIT License</a>.</li>
<li>This README and everything in <a href="https://github.com/frozenmartini/kohler-anthem-plus/tree/main/custom_components/kohler_anthem_plus/brand"><code>/brand/</code></a> and <a href="https://github.com/frozenmartini/kohler-anthem-plus/tree/main/protected-assets"><code>protected-assets/</code></a> are not licensed under the MIT License.</li>
<li>Kohler, Anthem, Anthem+ and Konnect are trademarks of Kohler Co. This project is not affiliated with, authorised by, or endorsed by Kohler Co., and is not a supported product.</li>
</ul>

<details><summary><ins>Details</ins></summary>

<h4>Prior art</h4>

<p>Two community projects came before this one: <a href="https://github.com/kenyonj/kohler-konnect-ha">kohler-konnect-ha</a> and <a href="https://github.com/yon/kohler-anthem">kohler-anthem</a>. Both cover the Anthem valve.</p>

<p>Early work on the valve side of this integration began from forks of them. That work was set aside, and the integration was then written from scratch, based on an independent reverse engineering of the Konnect app. The Anthem Plus side has been original work from the start. This integration shares no code with either project.</p>

<p>The API calls look alike because all three projects talk to the same Kohler service. <a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/prior_art.md">docs/prior_art.md</a> records where the findings differ.</p>

<h4>Materials not under the MIT License</h4>

<p>This README and everything in
<a href="https://github.com/frozenmartini/kohler-anthem-plus/tree/main/custom_components/kohler_anthem_plus/brand"><code>/brand/</code></a>
and <a href="https://github.com/frozenmartini/kohler-anthem-plus/tree/main/protected-assets"><code>protected-assets/</code></a> are not licensed under the MIT
License. The original project materials among these items are Copyright © 2026 frozenmartini.
Third-party materials remain the property of their respective owners. These materials may be
displayed and copied as necessary for normal use, installation, development, and contribution to
this project, but may not be reused as the documentation or branding of a derivative or
independently distributed project without permission. See <a href="./NOTICE.md">NOTICE.md</a> for
details.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#license-and-trademarks">Full details in the user guide →</a></p>

</details>

</td>
</tr>
</table>
