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
  <a href="#install"><img src="https://img.shields.io/badge/HACS-custom-41BDF5" alt="HACS: custom repository"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2025.11%2B-41BDF5" alt="Home Assistant 2025.11 or later">
  <img src="https://img.shields.io/badge/source%20code-MIT-green" alt="Source code: MIT">
</p>

<p align="center">
  <sub>Unofficial. Not affiliated with or endorsed by Kohler.</sub>
</p>

</center>


<table cellpadding="6">
<tr>
<th width="49%"><h3>Anthem</h3><sub>THE VALVE CARD</sub></th>
<th width="2%" align="center"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/docs/images/vline-grey-70.svg" width="1" height="70" alt=""></th>
<th width="49%"><h3>Anthem Plus</h3><sub>THE CONTROLLER CARD</sub></th>
</tr>

<tr>
<td align="center" width="49%"><sub>IN THE KONNECT APP</sub><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/screenshots/konnect-anthem.png" width="300" alt="The Konnect app's Anthem screen">
</td>
<td width="2%" align="center"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/docs/images/vline-grey-465.svg" width="1" height="465" alt=""></td>
<td align="center" width="49%"><sub>IN THE KONNECT APP</sub><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/screenshots/konnect-anthem-plus.png" width="300" alt="The Konnect app's Anthem Plus screen">
</td>
</tr>

<tr>
<td align="center" width="49%"><sub>IN HOME ASSISTANT</sub><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/screenshots/ha-anthem-valve-dark.png" width="300" alt="The Anthem valve card in Home Assistant">
</td>
<td width="2%" align="center"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/docs/images/vline-grey-428.svg" width="1" height="428" alt=""></td>
<td align="center" width="49%"><sub>IN HOME ASSISTANT</sub><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/screenshots/ha-anthem-plus-dark.png" width="300" alt="The Anthem Plus card in Home Assistant">
</td>
</tr>

<tr>
<td valign="top" width="49%">
<b>HIGHLIGHTS</b><br><br>
<b>Per-outlet control</b> — every outlet is its own switch, in both zones.
<br><br>
<b>Endless Shower</b> — your shower is no longer capped at <b>60 minutes</b>. The moment the valve
shuts off, it goes back on automatically — same outlets, same temperature.
<br><br>
<b>Live outlet and temperature</b> — move a setpoint or flip an outlet and the water follows
immediately. No scene to apply, no confirm step.
<br><br>
<b>Every valve on the account</b> — one device per Anthem valve and per controller, each with
its own entities and settings.
</td>
<td width="2%" align="center"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/docs/images/vline-grey-340.svg" width="1" height="340" alt=""></td>
<td valign="top" width="49%">
<b>HIGHLIGHTS</b><br><br>
<b>Per-outlet and temperature sensors</b> — what the controller sees, outlet by outlet.
<br><br>
<b>Start the default shower</b> — one switch, no scene to pick first.
<br><br>
<b>Stop everything at once</b> — one switch ends the shower, music, steam and light together. The
touchscreen makes you stop each of them separately.
<br><br>
<b>Music, steam and light</b> — each reported as its own sensor. Music needs Kohler's
K-30319 amplifier; it is not built into the controller.
</td>
</tr>

<tr>
<td align="center" width="49%"><b>HARDWARE</b><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-valve.svg" width="84" alt="Digital valve"><br>
<sub><b>Digital Valve</b></sub><br>
+<br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-interface.svg" width="135" alt="Anthem interface"><br>
<sub><b>Anthem Interface</b><br>K-28214</sub>
</td>
<td width="2%" align="center"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/docs/images/vline-grey-324.svg" width="1" height="324" alt=""></td>
<td align="center" width="49%"><b>HARDWARE</b><br><br>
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
<td colspan="3">

<hr>

<center><p align="center">
<b>BOTH AT ONCE, 2 SYSTEMS COMBINED</b>
<br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/project/hw-combo.svg" width="483" alt="Anthem Plus interface plus system controller plus Anthem interface">
<br>
<sub><b>Anthem Plus System</b>&emsp;+&emsp;<b>Anthem Interface</b></sub>
<br><br>
Plug the <b>System Controller</b> into a valve port and add an <b>Anthem Interface (K-28214)</b>
into the other, and the Anthem Plus system gains full Anthem shower control alongside everything it
already does. The two stay in step — start at either panel and the other follows — and Home
Assistant shows <b>both cards</b>, valve and controller, as two devices working in tandem.
<br><br>
<b><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#using-both-together">How the combined system works →</a></b>
</p></center>

<hr>

</td>
</tr>

<tr>
<td colspan="3">

<h3 id="real-time-state">MQTT real-time state</h3>

<p>Kohler's cloud tells Home Assistant the moment anything changes, and this integration simply
listens. Nothing here needlessly checks the shower's state every 10 seconds.
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#how-it-works">How it works →</a></p>

<ul>
<li><b>It is live.</b> Open an outlet at the touchscreen, nudge the temperature in the Konnect app,
or let the shower stop itself — Home Assistant knows as it happens, not on the next check.</li>
<li><b>Nothing slips past.</b> A shower is full of brief moments: a pause, a shut-off, the restart
right behind it. Each one arrives instantly, with no changes lost between checking intervals.</li>
<li><b>Automations fire on the moment.</b> The trigger is the event itself, so nothing runs a
minute late.</li>
<li><b>Easy on your network — and on Kohler's.</b> No constant asking, no signing in over and over.
The connection stays open and waits.</li>
</ul>

<hr>

<h3 id="custom-shower">Custom shower service*</h3>

<p>Create a custom shower action for your automations. Choose the outlets and the temperatures you
want, and the whole shower reaches the valve as one command.</p>

<p>In the automation editor, search for <b>Kohler Anthem Plus: Custom shower</b>. Or,
<code>kohler_anthem_plus.custom_shower</code> in YAML.</p>

<p><b>No pausing warm-up.</b> Keep the shower on after the valve's warm-up is finished.
Your shower will no longer pause and wait for you to resume.</p>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#kohler_anthem_pluscustom_shower">Every field of the action, with examples →</a></p>

<table cellpadding="6" align="center">
<tr>
<td align="center" width="49%" valign="top"><sub>ADD THE ACTION</sub><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/screenshots/ha-custom-shower-picker-dark.png" width="300" alt="The Custom shower action in Home Assistant's Add action picker">
</td>
<td width="2%" align="center"><img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/docs/images/vline-grey-465.svg" width="1" height="465" alt=""></td>
<td align="center" width="49%" valign="top"><sub>CHOOSE OUTLETS AND TEMPERATURE</sub><br><br>
<img src="https://raw.githubusercontent.com/frozenmartini/kohler-anthem-plus/main/protected-assets/screenshots/ha-custom-shower-form-dark.png" width="300" alt="The Custom shower form, with a temperature slider and one toggle per outlet">
</td>
</tr>
</table>

<p><b>*Anthem only</b></p>

<hr>

<h3 id="automation-examples">Automation examples</h3>

<ul>
<li><b>Start the shower from the wall.</b> Bind it to a scene controller by the door — no phone,
no touchscreen.</li>
<li><b>Clear the steam afterwards.</b> Run the exhaust fan for 30 minutes after the water stops,
then shut it off.</li>
<li><b>Music on the same switch.</b> One press starts the shower and the playlist together —
on a system fitted with Kohler's K-30319 amplifier.</li>
<li><b>One switch ends everything.</b> No more turning off the shower, then the music, then the
steam, then the light — one command stops all of it.</li>
<li><b>Dim the lights when the water is ready.</b> The moment it reaches temperature, drop the
bathroom lights to where you want them.</li>
<li><b>Fill the tub on the way home.</b> Fifteen minutes of tub filler, timed to when you actually
arrive.</li>
</ul>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#automation-examples">Ready-to-paste YAML examples →</a></p>

<hr>

<h3 id="requirements">Requirements</h3>

<ul>
<li>Home Assistant <b>2025.11</b> or later</li>
<li>A Kohler Konnect account, with the shower already set up in the Konnect app</li>
<li><b>Internet access.</b> Control is cloud-only for both products. If Kohler's cloud is
unreachable, nothing here can turn the shower on or off.
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#when-a-device-drops-off-the-cloud">What you see when it drops →</a></li>
</ul>

<p>The only Python dependency is <code>paho-mqtt</code>, installed automatically.</p>

<hr>

<h3 id="install">Install</h3>

<p>This integration is <b>not in HACS's default store.</b> Add it as a custom repository.</p>

<b>Via HACS</b>
<p><a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=frozenmartini&amp;repository=kohler-anthem-plus&amp;category=integration"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open this repository in HACS on your Home Assistant"></a></p>
<p>That button opens this repository in HACS on your own instance, adds it as a custom repository
and offers the download. It needs <a href="https://my.home-assistant.io/">My Home Assistant</a>
set up in your browser. Otherwise, add it by hand:</p>
<ol>
<li>In HACS, open the ⋮ menu and choose <b>Custom repositories</b></li>
<li>Add <code>frozenmartini/kohler-anthem-plus</code> (or the full GitHub URL), category
<b>Integration</b></li>
<li>Find <b>Kohler Anthem Plus</b> in HACS and install it</li>
<li>Restart Home Assistant</li>
</ol>
<p>HACS installs from <b>releases</b>, not from the latest commit.</p>

<b>Manually</b>
<p>Copy the repository's <code>custom_components/kohler_anthem_plus/</code> directory into the
same path in your Home Assistant configuration directory, then restart Home Assistant. The
folder name must remain exactly <code>kohler_anthem_plus</code>.</p>

<hr>

<h3 id="setup">Setup</h3>

<p><b>Settings → Devices &amp; Services → Add Integration → Kohler Anthem Plus</b></p>

<p>Sign in with your Konnect account and you are done. The integration reads the account, works
out which hardware you have — valve model, how the outlets split across zones, whether a
controller is in front of it — and builds the matching devices itself. Your password is exchanged
for a token and never stored, and temperature units follow whatever your Konnect account already
uses.</p>

<p>There is no Configure dialog. Every setting that can change after setup is an entity on the
device page, where automations and dashboards can reach it too.</p>

<hr>

<h3 id="hardware">What works, and what does not</h3>

<b>Supported</b>
<ul>
<li><b>Kohler Anthem Digital Valve</b> — <code>K-28209</code>, <code>K-28210</code>,
<code>K-28211</code>, <code>K-28212</code>. One unit containing up to two zones, each with up to
three outlets. An installation that doesn't match one of the four still works — an unrecognised
outlet split produces a usable model rather than an error.</li>
<li><b>Anthem Interface</b> (<code>K-28214</code>) and <b>Anthem+ Interface</b>
(<code>K-28214-ASC</code>), with the <b>Anthem+ System Controller</b> (<code>K-27756</code>).</li>
</ul>

⚠️ <b>Not supported</b>
<ul>
<li><b>The older DTV systems.</b> A previous generation of Kohler digital showering, on a
different protocol entirely. Nothing here applies to them.</li>
<li><b>Kohler Duo Control.</b> No Wi-Fi and no Konnect connection, so there is nothing for an
integration to talk to.</li>
<li><b>The mechanical Anthem.</b> Kohler sells both under that name. Only the digital,
network-connected one has an API.</li>
</ul>

<hr>

<h3 id="contributing">Contributing</h3>

<p>Different hardware is the most useful thing anyone can contribute. Two things make a report
diagnosable:</p>

<ul>
<li><b><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#diagnostics">Download diagnostics</a></b> — on the integration card and both device pages. One JSON report
of the whole installation, with credentials and account identity redacted. On
anything other than a K-28212, this is the single most useful file you can send.</li>
<li><b><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md#the-report-log-switch">Report Log</a></b> — a switch on both device pages that captures every raw MQTT message
<i>and</i> the integration's own decision records (the run-time cutoff and warm-up trails) in one
file per switch-on, continuing across a Home Assistant restart so "it breaks when I restart"
stays one piece of evidence.</li>
</ul>

<p><b>Check both before sharing</b> — they carry device identifiers and show when the shower was
used. The reports folder lives inside the integration, so updating or reinstalling deletes it.</p>

<hr>

<h3 id="known-limitations">Known limitations</h3>

<ul>
<li><b>Cloud-only.</b> No local control path exists for either product.</li>
<li><b>No flow control.</b> Both interfaces overwrite the flow limits with their own
calibration, so a flow setting cannot be held accurately — not by this integration, and not by
the Konnect app either.</li>
<li><b>The API is undocumented</b> and Kohler can change it without notice.</li>
<li><b>Tested on specific firmware.</b> Anthem Plus controller 3.13, and 2.88 before it. Anthem
valve 00.74, valve body 10. A Kohler firmware update can change behaviour, and 3.13 did.</li>
</ul>

<p>This is an unofficial, community-built integration, reverse-engineered from Kohler's cloud
protocol. It is not a supported product, and it comes with no warranty of any kind. Anything that
can run water deserves that caution.</p>

<hr>

<h3 id="documentation">Documentation</h3>

<p><b><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/user_guide.md">The full guide</a></b> covers every entity, the
<code>custom_shower</code> and <code>send_valve_hex</code> actions, each feature in detail, automation examples and
troubleshooting.</p>

<p><b><a href="https://github.com/frozenmartini/kohler-anthem-plus/tree/main/docs">docs/</a></b> is a complete protocol reference, not just integration notes —
the valve command word byte by byte, both REST APIs, the MQTT message catalogue, and case studies
that work real showers through message by message. Start with
<a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/architecture.md">docs/architecture.md</a> for the two-device model.</p>

<hr>

<h3 id="prior-art">Prior art</h3>

<p><a href="https://github.com/frozenmartini/kohler-anthem-plus/blob/main/docs/prior_art.md">docs/prior_art.md</a> credits the two projects this one started
from — <a href="https://github.com/kenyonj/kohler-konnect-ha">kohler-konnect-ha</a> and
<a href="https://github.com/yon/kohler-anthem">kohler-anthem</a> — and records where their
readings differ from what the wire actually does.</p>

<hr>

<h3 id="licence-and-trademarks">License and trademarks</h3>

<p>The <a href="LICENSE">source code for this project is licensed under the MIT License</a>.</p>

<p>This README and everything in
<a href="custom_components/kohler_anthem_plus/brand/"><code>/brand/</code></a>
and <a href="protected-assets/"><code>protected-assets/</code></a> are not licensed under the MIT
License. The original project materials among these items are Copyright © 2026 frozenmartini.
Third-party materials remain the property of their respective owners. These materials may be
displayed and copied as necessary for normal use, installation, development, and contribution to
this project, but may not be reused as the documentation or branding of a derivative or
independently distributed project without permission. See <a href="NOTICE.md">NOTICE.md</a> for
details.</p>

<p>Kohler, Anthem, Anthem+ and Konnect are trademarks of Kohler Co. This project is not affiliated
with, authorised by, or endorsed by Kohler Co., and is not a supported product.</p>

</td>
</tr>
</table>
