Between April 3rd, 17:20 UTC and April 6th, 10:00 UTC, customers in the EU experienced elevated H10, H19, H21, and H26 errors. These errors accounted for less than 1% of the EU traffic during the impacted period. We sincerely apologize for any downtime arising from this issue and any adverse effects…

Resolved

After an extended monitoring period, this incident is now resolved. We'd like to thank everyone for their patience over the past few days and we would again like to apologise for any inconvenience caused during this time.

We will be publishing a full analysis as soon as possible, accessible via the incident page on the Heroku Status site.

Monitoring

Our current metrics show H10 and H21 errors in the EU region have returned to normal levels and have been stable for the past 10 hours. We are continuing to monitor for any recurrence, but for customers who have been waiting to deploy we believe it is now safe to do so.

Monitoring

Our engineers have pushed some changes that should mitigate the causes of the H10 errors. We will be closely monitoring the situation over the next few hours, as these changes take effect.

Please note, some applications will see a large performance drop, 5000ms connect times in the majority of requests, or H21 errors, instead of H10 errors.

Update

Our engineers are continuing to investigate the issue with increased H10 errors for EU apps. We will continue to update approximately every 6 hours, with the next one at about 0:00 UTC.

Update

Our engineers are still investigating the issue with increased H10 errors for EU apps.

The next update will be at 18:00UTC if the status of the investigation is still ongoing.

Update

Our engineers are continuing to investigate the issue with increased H10 errors for EU apps.

As mentioned previously, this issue is more likely to be triggered during new releases - at this point we'd recommend holding off any non-essential deploys for as long as possible, or until the incident is finished.

As part of ongoing maintenance work, EU apps may also encounter H19 errors for some requests.

Update

Following the scheduled EU maintenance on April 3rd, the dyno cache on a subset of our EU routing nodes drifted out of sync with our database, leading some applications to see an increase in H10 errors. This was identified in incident 1089 and a manual resync by one of our engineers caused the H10 errors for the EU region to drop back to normal levels.

In incident 1090 we became aware that the number of H10s were rising again. This appears to relate to app releases (deploys and rollbacks) throughout the day in the EU region. Our engineers are continuing to mitigate the issue manually while continuing to investigate the root cause. These interventions are restricting the number of errors to a small percentage of the requests for the EU region.

This issue is more likely to be triggered during new releases - at this point we'd recommend holding off any non-essential deploys for as long as possible, or until the incident is finished.

Update

Our engineers are continuing to investigate. H10 errors are still affecting a small number of EU apps.

Issue

Our engineers are continuing to investigate “H10 App Crashed” errors

Investigating

Our engineers are investigating a reoccurrence of “H10 App Crashed” errors.
