# Score Viewer, CSV imports and rivals

## Check personal bests

Open **Tool → Score Viewer** to review recorded scores, personal bests and VOLFORCE. To show comparisons on stream while selecting a song, use an [OBS template](obs.md).

## Import scores from CSV

Choose **Tool → Import score CSV** and select one of these files.

- An official score CSV from the arcade version of SOUND VOLTEX
- The `sdvx_score.csv` file that SDVX Helper saves when you exit (in `out/` by default)

You cannot currently import an official Konasute CSV.

For arcade scores, SDVX Helper asks whether to merge them with your personal bests. Cancel at this prompt if you want to keep arcade and Konasute scores separate.

Both types of import count toward personal bests without adding individual plays to your history.

## Add a rival

Open **File → Configure → Rival**. Some labels on this tab appear in Japanese. Enter the rival’s name in **名前**, paste the sharing link for their score CSV into **URL**, then click **追加** (Add). You can compare scores on individual charts or in `rival.html`.

![Rival settings for entering a name and a shared CSV link](assets/gui/en-rival.png)

For [sdvx_helper portal](https://sh-portal.maya2silence.com) integration, open **File → Configure → Portal**.
