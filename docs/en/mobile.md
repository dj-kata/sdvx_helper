# Mobile score viewer

## Connect your phone

1. Open **File → Configure → Features** and enable **Start mobile score viewer server**.
2. Connect the PC and phone to the same local network. If your PC has several network connections, choose the one on your phone’s network under **Network interface for mobile URL**. The default is **Automatic**.
3. Click **OK**. Enter the **Mobile viewer URL** shown in the main window into your phone’s browser. On the PC, you can click the link directly.

Selecting a network interface changes the IP address shown in the URL. It does not restrict which devices can connect.

Use the server only on a trusted local network. If the page fails to load, check that the server is running and Windows Firewall allows connections from that network.

![Features with the mobile score viewer enabled](assets/gui/en-mobile.png)

## Save a summary of today’s plays

Open **RECEIPT** and choose a layout. Save the image from the new browser tab.

- **V2 LAYOUT** creates an image listing today’s plays.
- **V1 LAYOUT** opens the receipt already saved on your PC (`out/summary_full.png`). If you don’t have that file yet, choose **V2 LAYOUT**.

## Combine images and share scores

1. Open **SAVED IMAGES** and select the results to include.
2. Tap **CREATE IMAGE** and save the combined image to your device.
3. Tap **POST TO X** to open a draft containing the selected scores. Attach the saved image yourself before posting.

To share a personal best, open the chart details and tap **POST BEST TO X**.

## Temporary images

**File → Configure → Features → Keep all result images during this session** is on by default. **SAVED IMAGES** and play history use the saved file when available and fall back to the temporary image. **SAVED IMAGES** also includes temporary images for unrecognized songs.

Temporary images follow your crop settings and include the rival ranking when available and enabled. SDVX Helper deletes temporary images when you exit or turn off the option and apply the change.
