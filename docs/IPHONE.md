# Wishlist on iPhone

The iPhone app is a companion to Wishlist Researcher on your Windows computer. Research uses your configured local Mellum server (normally `http://localhost:1235/v1`). History and watched products are shared with the computer. Daily checks and Telegram alerts continue to run on Windows; they do not depend on keeping the iPhone app open.

The computer must be on and reachable for new research, manual price checks and History changes. The iPhone keeps the last results for offline reading and labels connection failures. A progress bar shows completed work when a count is known, and a moving indicator while the model or another step has no known count. A completed check can still contain unavailable products; only verified merchant prices update the saved baseline.

## Install through SideStore

1. Download `Wishlist-iPhone.ipa` from the release. This is an unsigned **iPhone device** build; SideStore signs it for your device.
2. Set up SideStore using its [official installation instructions](https://docs.sidestore.io/docs/installation/install). Enter Apple Account details only in the official device/signing tools.
3. Import the IPA in SideStore. Signing, trusting the app, Developer Mode and refresh requirements are handled on your device.

An IPA that has not successfully completed the iPhone build workflow is not a tested installable release. Simulator builds and source folders cannot be installed with SideStore.

## Connect to Windows

The companion connection is off until you start it in the Windows app. Choose your computer's private network address and use the connection controls to create a pairing code. The app explains the access before starting it. Pairing lets the phone view your Wishlist History, start research and price checks, and remove individual watched products.

Paste the pairing code into the iPhone's Connect tab. The phone saves it in its Keychain and verifies the computer's certificate on every connection. The Windows model URL, provider keys and Telegram credentials remain on Windows. Keep the pairing code private. Stop the connection from Windows when it is no longer needed.

Use a trusted private network. The app does not configure a router, public tunnel or automatic firewall exception. Windows may ask you to allow the connection on your private network. Do not enable public-network access. If the computer changes address, update the Windows connection and pair again.

## Daily tracking

Manage the daily time and Telegram settings in Windows History. The iPhone's Check prices action performs an extra manual check; it does not change the daily schedule. Search and removal affect the same watched-product list used by Windows. Prices and delivered totals remain estimates with the existing shipping, tax and quantity rules.

## Build from source

The `Build iPhone companion` workflow uses Xcode on a macOS runner. It generates the project from `ios/project.yml`, builds for `generic/platform=iOS` in Release mode, verifies the device architecture, and packages `Payload/Wishlist.app` into `Wishlist-iPhone.ipa`. The build has code signing disabled so SideStore can sign it for your account.
