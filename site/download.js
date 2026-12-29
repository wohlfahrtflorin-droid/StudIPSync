(() => {
  const downloadLink = document.querySelector("[data-download-link]");
  if (!downloadLink) {
    return;
  }

  const LATEST_RELEASE_API =
    "https://api.github.com/repos/wohlfahrtflorin-droid/StudIPSync/releases/latest";

  function selectWindowsAsset(assets) {
    if (!Array.isArray(assets)) {
      return null;
    }
    const exeAssets = assets.filter(
      (asset) =>
        asset &&
        typeof asset.name === "string" &&
        typeof asset.browser_download_url === "string" &&
        asset.name.toLowerCase().endsWith(".exe")
    );
    return (
      exeAssets.find((asset) => asset.name.toLowerCase().includes("setup")) ||
      exeAssets[0] ||
      null
    );
  }

  let resolvedAsset = null;
  const assetPromise = fetch(LATEST_RELEASE_API, {
    headers: { Accept: "application/vnd.github+json" },
  })
    .then((response) => (response.ok ? response.json() : null))
    .then((release) => {
      const asset = selectWindowsAsset(release && release.assets);
      if (!asset) {
        return null;
      }
      resolvedAsset = asset;
      downloadLink.href = asset.browser_download_url;
      downloadLink.setAttribute("download", asset.name);
      downloadLink.title = `${asset.name} herunterladen`;
      return asset;
    })
    .catch(() => null);

  downloadLink.addEventListener("click", (event) => {
    if (resolvedAsset) {
      return;
    }
    event.preventDefault();
    const fallbackUrl = downloadLink.href;
    const timeout = new Promise((resolve) => setTimeout(() => resolve(null), 2000));
    Promise.race([assetPromise, timeout]).then((asset) => {
      window.location.assign(asset ? asset.browser_download_url : fallbackUrl);
    });
  });
})();
