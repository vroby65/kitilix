# GitLab mirror

GitHub is the source repository. The public mirror is
https://gitlab.com/vroby65/kitilix.

The `Mirror to GitLab` GitHub Actions workflow synchronizes all branches and tags,
including updates and deletions. It runs on pushes where the workflow exists,
on branch/tag creation and deletion, and on a schedule every 30 minutes.
GitHub can delay scheduled runs. Use **Actions → Mirror to GitLab → Run workflow**
for a manual update. Keep this workflow on the default GitHub branch.

The workflow requires the repository secret `GITLAB_MIRROR_SSH_KEY`. Its public
key is the reusable **GitHub to GitLab mirror** deploy key on GitLab. Enable that
key with write access on each destination project, and permit it to push to
protected branches. Destination paths must match their GitHub repository paths.

Make changes on GitHub: updates made directly on GitLab can be overwritten.
This mirrors Git history, not issues, pull requests, or release attachments.
