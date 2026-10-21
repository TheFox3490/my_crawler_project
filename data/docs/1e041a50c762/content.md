Beginning on February 2nd, between 14:29:38 UTC and 20:18:24 UTC, our customers experienced write permission failures to the `/dev`

area of the file system, in particular `/dev/null`

. We accept full responsibility for any downtime arising from this issue and apologize for negative effects our custom…

Resolved

This incident is now resolved. All new dynos that boot are no longer affected by this. If you're still seeing issues, please restart your affected dynos via the CLI with `heroku ps:restart`

.

Monitoring

The issue has been solved on servers in all regions now. The fix will only apply to newly booted dynos though. If you're being impacted by this incident still, restarting your dynos via the CLI with `heroku ps:restart`

will get things working again.

Update

The issue has been solved on all servers in the EU region. The fix will only apply to newly booted dynos though. If you're being impacted by this incident in EU, restarting your dynos via the CLI with `heroku ps:restart`

will get things working again. The fix is being rolled out for the US now.

Update

We've identified the cause of the issue and are working on getting this fixed on all affected servers.

Issue

We're currently investigating an issue involving permission errors encountered when attempting to write to the filesystem on some dynos.

Investigating

Engineers are investigating potential issues with the Heroku platform.
