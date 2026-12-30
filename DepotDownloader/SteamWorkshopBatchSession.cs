// This file is subject to the terms and conditions defined
// in file 'LICENSE', which is part of this source code package.

// Modified by Workshop Batch Contributors on 2026-12-30 for isolated Workshop batch downloads.

using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Threading;
using System.Threading.Tasks;
using SteamKit2.Internal;

namespace DepotDownloader;

internal sealed class SteamWorkshopBatchSession(WorkshopBatch plan) : IWorkshopBatchSession
{
    public bool Open(CancellationToken token)
    {
        var config = ContentDownloader.Config;
        config.UseQrCode = plan.Qr;
        config.RememberPassword = plan.Remember;
        config.SkipAppConfirmation = plan.NoMobile;
        config.MaxDownloads = plan.MaxDownloads;
        config.LoginID = plan.LoginId;
        if (plan.Remember) AccountSettingsStore.LoadFromFile("account.config");
        else AccountSettingsStore.StartEphemeral();
        return Program.InitializeSteam(plan.Username, plan.Password, token);
    }

    public Task<bool> HasAppAccess(uint appId, CancellationToken token) => ContentDownloader.HasWorkshopAppAccess(appId, token);
    public Task<IReadOnlyList<PublishedFileDetails>> Resolve(uint appId, ulong[] ids, CancellationToken token) =>
        ContentDownloader.ResolveWorkshopItems(appId, ids, token);

    public async Task Download(uint appId, PublishedFileDetails item, string stage, CancellationToken token)
    {
        if (string.IsNullOrEmpty(item.file_url))
        {
            await ContentDownloader.DownloadWorkshopManifest(appId, item.hcontent_file, stage, token);
            return;
        }
        using var http = HttpClientFactory.CreateHttpClient(allowRedirect: false);
        await DownloadWebFile(item, stage, http, token);
    }

    internal static async Task DownloadWebFile(PublishedFileDetails item, string stage, HttpClient http, CancellationToken token)
    {
        var uri = WorkshopPaths.CheckWebUri(item.file_url);
        var path = Path.Combine(stage, Path.Combine(WorkshopPaths.CheckRelativeFile(item.filename)));
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        using var response = await http.GetAsync(uri, HttpCompletionOption.ResponseHeadersRead, token);
        if (response.StatusCode == HttpStatusCode.TooManyRequests) throw new BatchError("rate_limited", true);
        if (response.StatusCode != HttpStatusCode.OK) throw new BatchError("web_download_failed");
        if (response.Content.Headers.ContentLength is long n && (ulong)n != item.file_size)
            throw new BatchError("web_size_mismatch");
        using var stream = await response.Content.ReadAsStreamAsync(token);
        using var file = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        await CopyExact(stream, file, item.file_size, token);
    }

    internal static async Task CopyExact(Stream input, Stream output, ulong expected, CancellationToken token)
    {
        var buffer = new byte[81920];
        ulong count = 0;
        int read;
        while ((read = await input.ReadAsync(buffer, token)) != 0)
        {
            if ((ulong)read > expected - count) throw new BatchError("web_size_mismatch");
            await output.WriteAsync(buffer.AsMemory(0, read), token);
            count += (ulong)read;
        }
        if (count != expected) throw new BatchError("web_size_mismatch");
    }

    public void Close() => ContentDownloader.ShutdownSteam3();
}
