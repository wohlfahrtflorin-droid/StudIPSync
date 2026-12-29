(() => {
  const downloadLink = document.querySelector("[data-download-link]");
  if (!downloadLink) {
    return;
  }

  const LATEST_RELEASE_API =
    "https://api.github.com/repos/wohlfahrtflorin-droid/StudIPSync/releases/latest";

  fetch(LATEST_RELEASE_API, {
    headers: { Accept: "application/vnd.github+json" },
  })
    .then((response) => (response.ok ? response.json() : null))
    .then((release) => {
      if (!release || !Array.isArray(release.assets)) {
        return;
      }
      const setupAsset = release.assets.find(
        (asset) =>
          asset &&
          typeof asset.name === "string" &&
          typeof asset.browser_download_url === "string" &&
          /^StudIPSync-Setup-.*\.exe$/i.test(asset.name)
      );
      if (setupAsset) {
        downloadLink.href = setupAsset.browser_download_url;
        downloadLink.setAttribute("download", setupAsset.name);
        downloadLink.title = `${setupAsset.name} herunterladen`;
      }
    })
    .catch(() => {});
})();
