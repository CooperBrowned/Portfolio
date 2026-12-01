// Click a figure image or video to see it full size, uncropped. Click anywhere or press Esc to close.
(function () {
  var items = document.querySelectorAll('.figrow img, .figrow video');
  if (!items.length || !window.HTMLDialogElement) return;
  var box = document.createElement('dialog');
  box.className = 'zoom';
  box.innerHTML = '<img alt=""><video muted loop playsinline></video><p></p>';
  document.body.appendChild(box);
  var big = box.querySelector('img'), vid = box.querySelector('video'), cap = box.querySelector('p');
  box.addEventListener('click', function () { box.close(); });
  box.addEventListener('close', function () {
    big.removeAttribute('src');
    vid.pause();
    vid.removeAttribute('src');
    vid.load();
  });
  items.forEach(function (el) {
    el.classList.add('zoomable');
    el.addEventListener('click', function () {
      var isVid = el.tagName === 'VIDEO';
      big.hidden = isVid;
      vid.hidden = !isVid;
      if (isVid) {
        vid.poster = el.poster;
        vid.src = el.currentSrc || el.src;
        vid.currentTime = 0;
        try { vid.currentTime = el.currentTime; } catch (e) {}
        vid.play();
      } else {
        big.src = el.currentSrc || el.src;
        big.alt = el.alt;
      }
      var fig = el.closest('figure'), fc = fig && fig.querySelector('figcaption');
      cap.textContent = fc ? fc.textContent : '';
      box.showModal();
    });
  });
})();
