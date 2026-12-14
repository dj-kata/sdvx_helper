# Result images and play history

Once capture is working, SDVX Helper reads the song, chart and scores from each result screen. Open **Tool → Score Viewer** to review your plays.

## Save images automatically

Go to **File → Configure → Image Saving**. Enable **Auto-save result screen**, choose a folder and select PNG or JPG. You can also crop the image to the result information area or save only plays that improve a personal best.

Enable **Draw rival ranking on result images** to add a ranking in the lower right. Each row shows rank, name, clear lamp, score and EX score. Your row uses the score from the current play. If the ranking is too long, the last line shows how many players are omitted.

SDVX Helper automatically saves one image per play, even if the same result screen appears again. Automatic saving resumes when the next play begins.

![Image Saving with automatic saving and rival rankings enabled](assets/gui/en-results.png)

## Save or share a screenshot

Press **F6** or choose **File → Save Image** to capture the current screen. Use the [mobile score viewer](mobile.md) to combine result images linked to your play history.

## If a song title is missing

Check the orientation in [Capture Settings](capture.md) and make sure the entire game screen, including the jacket, is visible. If only specific songs are affected, please include the song title, difficulty and capture method in a [GitHub issue](https://github.com/dj-kata/sdvx_helper/issues).

### Image reports to Discord

The public release sends no images for recognition reports by default. If you configure Discord reporting for unrecognized songs, SDVX Helper sends a cropped result image when it cannot identify a song. In Score Viewer edit mode, it sends the jacket image when you register an unrecognized jacket or one that differs from the image on file.
