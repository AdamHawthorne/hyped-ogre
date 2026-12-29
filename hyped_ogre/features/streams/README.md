# Twitch and YouTube streams

The saved Streams panel refreshes when the bot starts. Use /streams setup only if the panel is missing. Existing Twitch registrations and removal buttons stay valid. Both platforms share the three-channel limit per member.

Enable YouTube Data API v3 in Google Cloud and set YOUTUBE_API_KEY as a server secret restricted to that API. Never paste a key in Discord. Without it, YouTube registration explains the missing configuration and Twitch continues normally.

Use the YouTube button with @handle, a youtube.com/@handle link or a channel ID. Ogre saves the stable channel ID. Test with a public broadcast, then end it and check the notice disappears. Unlisted test streams are intentionally excluded.

Ogre checks six channels per two-minute cycle in rotation, with two list requests per channel plus a channel lookup at registration. Public live videos must appear in the latest 49 channel uploads to be discovered. Once detected, the video is also checked by ID. YouTube indexing can delay or omit a live event. One live notice per channel. Failed checks retain the previous state.
